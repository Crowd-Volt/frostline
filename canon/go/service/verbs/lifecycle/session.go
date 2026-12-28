// Package lifecycleverbs holds the verb handlers of the device lifecycle family: the internal verb _session today, up, down,
// ps, devices and apps as they flip to Go.
package lifecycleverbs

import (
	"bytes"
	"cmp"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// Store is the session API of the core's state store (adapters/sqlite): the only authority for a device's session
// record and a run's boot record (W2-lifecycle design 2.1; root ruling 11-26 "one state store").
type Store interface {
	Session(ctx context.Context, key string) ([]byte, int64, bool, error)
	PutSession(ctx context.Context, key string, doc []byte, gone func(stored []byte) bool, box ...lifecycle.BoxState) (int64, error)
	MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
		box ...lifecycle.BoxState) (bool, int64, error)
	// SwapSessions exchanges the records of two keys, each still holding the session named (bet2 prepared devices).
	SwapSessions(ctx context.Context, a, b, idA, idB string) error
	// MoveSession puts the live session id at key from under key to, which holds none live (up --state takes a paused copy).
	MoveSession(ctx context.Context, to, from, id string) error
	// ForgetSession takes the record at key away.
	ForgetSession(ctx context.Context, key string) error
	// Sessions is every record, read at one moment.
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	// MovedSession is the record of session id under a key other than from (a swap or a move put it there): that key, the
	// document and its revision. A moved session's supervisor and control server read their record by id, every 2 s.
	MovedSession(ctx context.Context, from, id string) (key string, doc []byte, rev int64, found bool, err error)
	// SessionsChanged is closed at the next change to the session record at key.
	SessionsChanged(key string) <-chan struct{}
	// DeviceOwner and RunOwner are the ownership store's two questions.
	DeviceOwner(ctx context.Context, device string) (string, bool, error)
	RunOwner(ctx context.Context, run string) (string, bool, error)
	PutBoot(ctx context.Context, run string, doc []byte) error
	Boot(ctx context.Context, run string) ([]byte, bool, error)
	// PutRunDoc, RunDoc and RecentRunDocs keep the run's own copy of its session record (ports.RunSession).
	PutRunDoc(ctx context.Context, run string, kind ports.RunDocKind, doc []byte) error
	RunDoc(ctx context.Context, run string, kind ports.RunDocKind) ([]byte, bool, error)
	RecentRunDocs(ctx context.Context, kind ports.RunDocKind, limit int) ([]ports.RunDocRow, error)
	// AppRecords, PutAppLaunch: the app registry's records, which the Python `up` reads and writes through _session.
	AppRecords(ctx context.Context) (map[string]ports.AppRecord, error)
	PutAppLaunch(ctx context.Context, entry string, launch []byte) error
	// FlowRunDocs is every kept flow run's document.
	FlowRunDocs(ctx context.Context) ([]json.RawMessage, error)
	// IsRecordError reports a refusal of a malformed key, run id or document (a usage error, not a store failure).
	IsRecordError(err error) bool
	// ValidRun reports whether run is a run id a record can name.
	ValidRun(run string) error
}

// Session serves _session.
type Session struct {
	Store Store
	// Gone reports whether a stored record that is not over is dead all the same (service.Judge), so a new session may
	// replace it.
	Gone func(stored []byte) bool
	// Boost is the share launch boost (nil: none): told of the device whose warm-pool standby a merge claims (claimPublished).
	Boost ports.LaunchBoost
	// Freezer holds a free warm-pool standby still while it waits (nil: none): a write that makes a record a free standby
	// starts its watch, and one that makes it not free (a claim, an expiry, a stop, a new record) thaws it before the write is
	// answered (standbyWrite).
	Freezer ports.StandbyFreezer
	// Reached says whether this core reaches the supervisor of a session record (nil: not asked). A claim of a warm-pool standby
	// whose supervisor it does not reach is refused (errStandbyUnreached): the phone would come up and answer nobody.
	Reached func(ctx context.Context, record []byte) bool
	lists   map[string]*pendingList // the unsent pages of lists in progress, by cursor
	// Prepared keeps the devices' prepared devices (prepared-take, prepared-refill); nil refuses them (a core that cannot fork
	// or pause devices).
	Prepared *Prepared
	// ShellOf is the agent session whose agent started a process from its own shell (session.Store.ShellOf); nil knows none.
	ShellOf func(pid int) *agentsession.Record
	// Typed says that the agent itself typed the command that process is (session.Store.Typed); nil says no.
	Typed func(pid int) bool
	ahead *ahead // told of the devices whose warm phone waits (Family shares it with up)
	// State is the state folder: runs/ID under it receives the projections.
	State string
	mu    sync.Mutex // guards lists
}

// errStandbyUnreached refuses the claim of a kept phone that answers nobody: a core that stopped while the phone started took the
// supervisor's control channel with it, and nothing can give it another.
var errStandbyUnreached = errors.New("the phone kept ready for this device does not answer: Frostline's service was stopped while it started")

// soloKey is the store key of the solo session, which no device record owns.
const soloKey = "@solo"

var errSessionUsage = errors.New("usage: _session get|wait|put|merge|list|live|prepared-take|prepared-refill DEVICE [--doc JSON] [--fields JSON] [--expect JSON] | _session boot-put|boot-get|run-get RUN [--doc JSON] | _session run-recent N | _session app-list | _session run-copies | _session app-launch-put ENTRY [--doc JSON] | _session mine")

// Native is _session, ready to register. A put or a merge converges (a replace; a compare-and-set that a repeat finds already
// done), and a get or a list reads.
func (h *Session) Native() service.Native {
	return service.Native{Name: "_session", Handle: h.Handle, Repeat: service.Converges}
}

// Handle serves the internal verb _session, the only way the Python CLI reads or writes a session record:
//
//	_session get DEVICE                  → {"doc": {...}|null, "rev": N}
//	_session get DEVICE --expect {"id": S} → {"doc": {...}, "key": K} session S at the key K a swap moved it to, or {"doc": null}
//	_session wait DEVICE --doc {"rev": N, "ms": M} → as get, once the record's revision is no longer N, or after M ms (Session.wait)
//	_session put DEVICE --doc D          → {"wrote": true, "rev": N}      replace
//	_session merge DEVICE --doc D --fields F [--expect E]  → {"wrote": bool, "rev": N}   compare-and-set merge
//	_session list [CURSOR]               → {"sessions": {DEVICE: doc}, "next": CURSOR?} one reply-sized page of one
//	                                       snapshot, or {"expired": true}: the snapshot is gone, list again
//	_session live                        → the same, without the records whose state is ended or failed (later pages: list CURSOR)
//	_session boot-put RUN --doc D        → {"wrote": true}
//	_session boot-get RUN                → {"doc": {...}|null}
//	_session run-get RUN                 → {"doc": {...}|null}          the run's own copy of its session record
//	_session run-recent N                → {"runs": [{"run": ID, "doc": {...}}]}   the N runs written last, newest first
//	_session app-list                    → {"apps": {ENTRY: {"by": ACCOUNT|null, "launch": {...}|null}}}   the registry's records
//	_session run-copies                  → {"copies": [{"dir": DIR, "receipt_sha256": SHA}]}   the launches' copies that kept flow runs name
//	_session app-launch-put ENTRY --doc D → {"wrote": true}              replace an app's stored launch recipe (no doc clears it)
//	_session prepared-take DEVICE --doc A → {"swapped": bool, "why"?: ...}  a launchApp's prepared device (Prepared.Take)
//	_session prepared-refill DEVICE      → {"refill": bool}               prepare DEVICE's next prepared device (Prepared.Refill)
//	_session mine                        → {"session": ID, "device": DEVICE, "means": DEVICE|"", "idle": bool, "typed": bool} the agent session
//	                                       whose own shell the calling process is of, {} for none (Session.mine)
//
// DEVICE is a device name or "@solo". The core's own account calls it (the steps the core runs, and the front). After a put or a
// merge the core keeps the run's own copy of the record (run-get, run-recent): `run show`, report and doctor read it, never as authority.
func (h *Session) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	args, ok := service.TypedArguments(c.Args).(*schema.InternalSessionArgs)
	if !ok || args.Action == nil {
		return refusal(wire.CodeUsage, errSessionUsage), nil
	}
	key := deref(args.Device)
	if *args.Action == "put" && h.newRun(ctx, key, deref(args.Doc)) {
		if f := c.MarkLaunched(key); f != nil { // a launch the runtime publishes (a flow's cold launch) marks as up does
			return f.Outcome(), nil
		}
	}
	if *args.Action == "put" || *args.Action == "merge" { // before the record can be read
		if err := markPrivateRun(c, key, deref(args.Doc)); err != nil {
			return refusal(wire.CodeDeviceFailure, err), nil
		}
	}
	own := []lifecycle.BoxState{lifecycle.BoxState(h.State)}
	var result any
	var err error
	if *args.Action == "mine" {
		result, err = h.mine(ctx, c)
	} else if action := *args.Action; (action == "prepared-take" || action == "prepared-refill") && h.Prepared != nil {
		result, err = h.Prepared.handle(ctx, c, action, key, deref(args.Doc))
	} else {
		result, err = h.run(ctx, action, key, args, own)
	}
	if h.Store.IsRecordError(err) || errors.Is(err, errSessionUsage) {
		return refusal(wire.CodeUsage, err), nil
	}
	var illegal *lifecycle.TransitionError
	if errors.As(err, &illegal) {
		return transitionRefusal(illegal), nil
	}
	if errors.Is(err, errStandbyUnreached) {
		f := service.FailCode(wire.CodeStaleSession, err.Error()) // the claimer ends this standby and starts the device anew
		f.Class = service.ClassDeviceFailed
		return f.Outcome(), nil
	}
	if err != nil {
		return refusal(wire.CodeDeviceFailure, err), nil
	}
	body, err := json.Marshal(result)
	if err != nil {
		return refusal(wire.CodeDeviceFailure, err), nil
	}
	return service.Reply{Code: 0, Started: true, Result: body}, nil
}

// mine is who the calling process belongs to, for the front: an agent's own shell works on its session's device, so that a command that
// names no device, `frostline run` and the session's scripts all mean one device. Device is the session's own ("" when that is the one
// started without --device), which a command that starts one takes. Means is the one a command that names none means now: the
// session's own while it is up, else "" while a device a person started without a name is up, as before there was a session, else the
// one of the two that ran last. Idle says that none of them is up.
func (h *Session) mine(ctx context.Context, c *service.Request) (any, error) {
	if h.ShellOf == nil {
		return map[string]any{}, nil
	}
	record := h.ShellOf(int(c.Principal.PID))
	if record == nil {
		return map[string]any{}, nil
	}
	typed := h.Typed != nil && h.Typed(int(c.Principal.PID))
	device := cmp.Or(record.Named, record.DeviceName())
	if device == ports.SoloDevice {
		return map[string]any{"session": record.ID, "typed": typed}, nil
	}
	all, err := h.Store.Sessions(ctx)
	if err != nil {
		return nil, err //nolint:wrapcheck // the store's own words
	}
	var own, plain ran
	for key, doc := range all {
		var now struct {
			State string  `json:"state"`
			Up    float64 `json:"t_up"`
			Moved bool    `json:"plain_moved"` // a plain up's device that took a name (keepPlainMoved)
		}
		if json.Unmarshal(doc, &now) != nil {
			continue
		}
		up := !terminal(now.State) && (h.Gone == nil || !h.Gone(doc))
		switch {
		case key == device:
			own.add(up, now.Up)
		case key == soloKey, now.Moved && up:
			plain.add(up, now.Up)
		}
	}
	means := ""
	if own.up || !plain.up && own.since > plain.since {
		means = device
	}
	return map[string]any{"session": record.ID, "device": device, "means": means, "idle": !own.up && !plain.up, "typed": typed}, nil
}

// ran is whether a device runs, and when its last run began (0 for one that never ran).
type ran struct {
	since float64
	up    bool
}

func (r *ran) add(up bool, since float64) { r.up, r.since = r.up || up, max(r.since, since) }

// markPrivateRun marks the run a record of device key names as a private device's (service.Caller.MarkPrivateRun). A record of a private
// device that cannot be read is refused: its run would stay unmarked, and open. Any other is the store's to judge.
func markPrivateRun(c *service.Request, key, doc string) error {
	var next struct {
		ID  string `json:"id"`
		Run string `json:"run"`
	}
	if key == soloKey {
		return nil
	}
	if err := json.Unmarshal([]byte(doc), &next); err != nil && c.Private(key) {
		return fmt.Errorf("the record of a private device names no run: %w", err)
	}
	for _, run := range []string{next.ID, filepath.Base(next.Run)} {
		if run == "" || run == "." || run == "/" {
			continue
		}
		if err := c.MarkPrivateRun(key, run); err != nil {
			return err //nolint:wrapcheck // the book's own words
		}
	}
	return nil
}

// newRun says a put publishes a new run of device key (a launch): the stored record names another run, or there is none. The
// solo session's key is no device.
func (h *Session) newRun(ctx context.Context, key, doc string) bool {
	var next, stored struct {
		ID string `json:"id"`
	}
	if key == "" || key == soloKey || json.Unmarshal([]byte(doc), &next) != nil || next.ID == "" {
		return false
	}
	got, _, found, err := h.Store.Session(ctx, key)
	return err == nil && (!found || json.Unmarshal(got, &stored) != nil || stored.ID != next.ID)
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func refusal(code wire.Code, err error) service.Reply {
	return service.FailCode(code, err.Error()).Outcome()
}

// transitionRefusal is the typed reply to a state change domain/lifecycle refuses: nothing was written. The session the
// caller meant has moved on, so the code is stale_session; the data names the change.
func transitionRefusal(e *lifecycle.TransitionError) service.Reply {
	data, err := json.Marshal(map[string]string{"from": e.From, "to": e.To})
	if err != nil {
		data = nil
	}
	f := service.FailCode(wire.CodeStaleSession, e.Error())
	f.Class, f.Data = service.ClassDeviceFailed, data // the store's answer to a caller that stepped over a changed record: exit 20
	return f.Outcome()
}

func (h *Session) run(ctx context.Context, action, key string, args *schema.InternalSessionArgs, own []lifecycle.BoxState) (any, error) {
	store := h.Store
	doc := []byte(deref(args.Doc))
	expect, err := parseExpect(deref(args.Expect))
	if err != nil {
		return nil, err
	}
	switch action {
	case "get":
		got, rev, found, err := store.Session(ctx, key)
		if err != nil {
			return nil, err
		}
		if id, ok := expect["id"]; ok && (!found || !sameID(got, id)) {
			return h.moved(ctx, key, id)
		}
		return map[string]any{"doc": rawOrNull(got, found), "rev": rev}, nil
	case "wait":
		return h.answerOnChange(ctx, key, doc)
	case "put":
		kept, noteErr := h.withCoreNote(ctx, key, doc)
		if noteErr != nil {
			return nil, noteErr
		}
		doc = kept
		before, _ := h.freeStandby(ctx, key, nil)
		rev, err := store.PutSession(ctx, key, doc, h.Gone, own...)
		if err != nil {
			return nil, err
		}
		h.standbyWrite(ctx, key, before)
		h.keepRunCopy(ctx, doc)
		return map[string]any{"wrote": true, "rev": rev}, nil
	case "merge":
		var fields []string
		if json.Unmarshal([]byte(deref(args.Fields)), &fields) != nil {
			return nil, fmt.Errorf("%w: --fields is a JSON list of names", errSessionUsage)
		}
		if slices.Contains(fields, coreNote) {
			return nil, fmt.Errorf("%w: %s is the core's own note of a record (up --state writes it)", errSessionUsage, coreNote)
		}
		free, claims := h.claimPublished(ctx, key, doc, fields)
		if claims && h.Reached != nil && !h.Reached(ctx, free) {
			return nil, errStandbyUnreached
		}
		wrote, rev, err := h.merge(ctx, key, doc, fields, expect, own)
		if err != nil {
			return nil, err
		}
		if wrote && claims && h.Boost != nil {
			h.Boost.Begin(key)
		}
		return map[string]any{"wrote": wrote, "rev": rev}, nil
	case "list", "live":
		return h.list(ctx, key, action == "live")
	case "boot-put":
		if err := store.PutBoot(ctx, key, doc); err != nil {
			return nil, err
		}
		return map[string]any{"wrote": true}, nil
	case "boot-get":
		got, found, err := store.Boot(ctx, key)
		if err != nil {
			return nil, err
		}
		return map[string]any{"doc": rawOrNull(got, found)}, nil
	case "run-get":
		got, found, err := store.RunDoc(ctx, key, ports.RunSession)
		if err != nil {
			return nil, err
		}
		return map[string]any{"doc": rawOrNull(got, found)}, nil
	case "run-recent":
		return h.recentRuns(ctx, key)
	case "app-list":
		return h.appList(ctx)
	case "run-copies":
		return h.runCopies(ctx)
	case "app-launch-put":
		if err := store.PutAppLaunch(ctx, key, orNil(doc)); err != nil {
			return nil, err
		}
		return map[string]any{"wrote": true}, nil
	}
	return nil, errSessionUsage
}

// waitMax bounds one _session wait: under its Python caller's own limit for an answer (frostline_corecall.CALL_TIMEOUT_S, 10 s),
// which asks again.
const waitMax = 5 * time.Second

// answerOnChange is get's answer once the record at key has another revision than the caller read, or as it stands after the caller's
// time: a step that waits for its session (a warm phone's claim) hears of a change when it is written, and looks on no timer.
func (h *Session) answerOnChange(ctx context.Context, key string, doc []byte) (any, error) {
	var asked struct {
		Rev int64 `json:"rev"`
		MS  int64 `json:"ms"`
	}
	if json.Unmarshal(doc, &asked) != nil || asked.MS < 0 {
		return nil, fmt.Errorf("%w: a wait's --doc is {\"rev\": N, \"ms\": M}", errSessionUsage)
	}
	left := time.NewTimer(time.Duration(min(asked.MS, waitMax.Milliseconds())) * time.Millisecond)
	defer left.Stop()
	for over := false; ; {
		changed := h.Store.SessionsChanged(key) // taken before the read: a write between the read and the wait is not missed
		got, rev, found, err := h.Store.Session(ctx, key)
		if err != nil {
			return nil, err
		}
		if over || rev != asked.Rev {
			return map[string]any{"doc": rawOrNull(got, found), "rev": rev}, nil
		}
		select {
		case <-changed:
		case <-left.C:
			over = true
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
}

// swap exchanges the keys of device a's session idA and device b's session idB in one transaction (bet2 prepared devices,
// Prepared.Take); false when either key no longer holds the session named, or either is over. b must belong to the same
// account as a (the call's custody check covered a only).
func (h *Session) swap(ctx context.Context, a, b, idA, idB string) (bool, error) {
	if a == soloKey || b == soloKey {
		return false, fmt.Errorf("%w: a swap names two devices", errSessionUsage)
	}
	if same, err := h.sameOwner(ctx, a, b); err != nil || !same {
		if err == nil {
			err = fmt.Errorf("%w: devices %s and %s do not belong to the same account", errSessionUsage, a, b)
		}
		return false, err
	}
	if err := h.Store.SwapSessions(ctx, a, b, idA, idB); err != nil {
		if errors.Is(err, ports.ErrSwapChanged) {
			return false, nil
		}
		return false, err
	}
	for _, k := range []string{a, b} {
		if merged, _, found, gerr := h.Store.Session(ctx, k); gerr == nil && found {
			h.keepRunCopy(ctx, merged)
		}
	}
	return true, nil
}

// move puts session id, live at key from, under key to, which holds no live session (up --state takes a paused copy). The two
// keys must belong to the same account, as a swap's do: an owned copy never moves into an unowned name.
func (h *Session) move(ctx context.Context, to, from, id string) error {
	if to == soloKey || from == soloKey {
		return fmt.Errorf("%w: a move names two devices", errSessionUsage)
	}
	if same, err := h.sameOwner(ctx, to, from); err != nil || !same {
		if err == nil {
			err = fmt.Errorf("%w: devices %s and %s do not belong to the same account", errSessionUsage, to, from)
		}
		return err
	}
	if err := h.Store.MoveSession(ctx, to, from, id); err != nil {
		if errors.Is(err, ports.ErrSwapChanged) {
			return errors.New("a session changed while it was moved")
		}
		return err
	}
	if merged, _, found, gerr := h.Store.Session(ctx, to); gerr == nil && found {
		h.keepRunCopy(ctx, merged)
	}
	return nil
}

// coreNote is the field of a session record only the core writes: up --state's note of the state a device is at, and of a paused
// copy.
const coreNote = "at_state"

// withCoreNote is a put's doc with the core's note of the record it replaces: the stored one while the record is the same
// session's, none for a new session's. A put never writes the note itself (a writer that read the record carries it back as read).
func (h *Session) withCoreNote(ctx context.Context, key string, doc []byte) ([]byte, error) {
	var next map[string]json.RawMessage
	if !jsonObject(doc, &next) || next == nil {
		return doc, nil // the store refuses what is not one record
	}
	var stored map[string]json.RawMessage
	got, _, found, err := h.Store.Session(ctx, key)
	if err != nil {
		return nil, err
	}
	keep, had := json.RawMessage(nil), false
	if found && json.Unmarshal(got, &stored) == nil && jsonText(stored["id"]) != "" && jsonText(stored["id"]) == jsonText(next["id"]) {
		keep, had = stored[coreNote]
	}
	if cur, named := next[coreNote]; named == had && (!had || bytes.Equal(cur, keep)) {
		return doc, nil
	}
	if had {
		next[coreNote] = keep
	} else {
		delete(next, coreNote)
	}
	return json.Marshal(next)
}

// sameOwner says whether devices a and b belong to the same account: both owned by one, or neither owned.
func (h *Session) sameOwner(ctx context.Context, a, b string) (bool, error) {
	mine, okA, err := h.Store.DeviceOwner(ctx, a)
	if err != nil {
		return false, err
	}
	theirs, okB, err := h.Store.DeviceOwner(ctx, b)
	if err != nil {
		return false, err
	}
	return okA == okB && mine == theirs, nil
}

// sameID says whether the record doc is session id (a JSON string).
func sameID(doc []byte, id json.RawMessage) bool {
	var rec struct {
		ID json.RawMessage `json:"id"`
	}
	return json.Unmarshal(doc, &rec) == nil && jsonText(rec.ID) == jsonText(id)
}

// jsonText is a JSON string's value ("" for anything else).
func jsonText(raw json.RawMessage) string {
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return ""
	}
	return s
}

// moved is session id's record under a key other than from (bet2: a swap moved it there, and its supervisor follows it), with
// that key; {"doc": null} when no other key holds it.
func (h *Session) moved(ctx context.Context, from string, id json.RawMessage) (any, error) {
	if sid := jsonText(id); sid != "" {
		// its rev too: the moved session's supervisor re-reads its record when it changes
		key, doc, rev, found, err := h.Store.MovedSession(ctx, from, sid)
		if err != nil {
			return nil, err
		}
		if found {
			return map[string]any{"doc": json.RawMessage(doc), "key": key, "rev": rev}, nil
		}
	}
	return map[string]any{"doc": nil}, nil
}

// claimPublished is whether a merge of doc's fields claims the warm-pool standby the record at key holds: it writes a standby
// with a claimed_at over a record whose standby has none (frostline_warm_pool._up_warm's publication). The claimed launch starts
// here: the `up` that claims it answers only once the claimed app is ready, so its own Begin reads a record past its boot. A
// refused claim writes no claimed_at and falls back to a plain launch, whose up tells the boost as before. The record is returned
// as it stands before the claim.
func (h *Session) claimPublished(ctx context.Context, key string, doc []byte, fields []string) ([]byte, bool) {
	type standby struct {
		Standby json.RawMessage `json:"standby"`
	}
	var next, was standby
	if !slices.Contains(fields, "standby") || json.Unmarshal(doc, &next) != nil || claimedAt(next.Standby) == 0 {
		return nil, false
	}
	stored, _, found, err := h.Store.Session(ctx, key)
	return stored, err == nil && found && json.Unmarshal(stored, &was) == nil && given(was.Standby) && claimedAt(was.Standby) == 0
}

// Changed is closed at the next change to the session record at key: what a wait on a record reads it again on.
func (h *Session) Changed(key string) <-chan struct{} { return h.Store.SessionsChanged(key) }

// merge is a compare-and-set merge of the record at key, projected to its run folder when it wrote.
func (h *Session) merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage, own []lifecycle.BoxState) (bool, int64, error) {
	before, stored := h.freeStandby(ctx, key, fields)
	if h.Freezer != nil && before != "" && standbyClaimed(stored, doc, fields, before) {
		// SEC-3471 F2: a claim of a free standby thaws it, confirmed, before it writes. A thaw that fails refuses the claim
		// (not written: the claimer reads "the standby is no longer free" and launches cold), so no claim's request is ever
		// published to a frozen runner.
		if rerr := h.Freezer.Release(ctx, key, before); rerr != nil {
			slog.Warn("standby claim refused: its thaw failed", "device", key, "unit", before, "why", rerr.Error())
			return false, 0, nil
		}
		wrote, rev, err := h.Store.MergeSession(ctx, key, doc, fields, expect, own...)
		if err == nil && wrote {
			if merged, _, found, gerr := h.Store.Session(ctx, key); gerr == nil && found {
				h.keepRunCopy(ctx, merged)
			}
		}
		h.ahead.standby(key, true, false) // whoever claimed it has its step
		h.standbyWrite(ctx, key, "")      // released already; a claim that did not land leaves it free, watched again
		if err != nil {
			return false, 0, err
		}
		return wrote, rev, nil
	}
	wrote, rev, err := h.Store.MergeSession(ctx, key, doc, fields, expect, own...)
	if err != nil {
		return false, 0, err
	}
	if wrote {
		if merged, _, found, gerr := h.Store.Session(ctx, key); gerr == nil && found {
			h.keepRunCopy(ctx, merged)
		}
		if before != "" || slices.ContainsFunc(fields, standbyField) {
			h.standbyWrite(ctx, key, before)
		}
	}
	return wrote, rev, nil
}

// standbyField is a record field whose write can make a record a free warm-pool standby or end one (lifecycle.FreeStandby).
func standbyField(field string) bool {
	return field == "state" || field == "standby" || field == "stop_by" || field == "unit"
}

// freeStandby is the unit of the free standby the record at key holds before a write of fields (nil: the whole record), or "",
// and the record as read.
func (h *Session) freeStandby(ctx context.Context, key string, fields []string) (string, []byte) {
	if h.Freezer == nil && h.ahead == nil || fields != nil && !slices.ContainsFunc(fields, standbyField) {
		return "", nil
	}
	stored, _, found, err := h.Store.Session(ctx, key)
	if err != nil || !found {
		return "", nil
	}
	unit, _ := lifecycle.FreeStandby(stored)
	return unit, stored
}

// standbyClaimed says whether copying doc's fields into stored (MergeSession's rule: a field doc has, stop_by only over none)
// claims the free standby on unit: the record is then no longer free there, and its standby carries a claimed_at.
func standbyClaimed(stored, doc []byte, fields []string, unit string) bool {
	var cur, in map[string]json.RawMessage
	if json.Unmarshal(stored, &cur) != nil || json.Unmarshal(doc, &in) != nil || cur == nil {
		return false
	}
	for _, k := range fields {
		if v, ok := in[k]; ok && (k != "stop_by" || isNullField(cur[k])) {
			cur[k] = v
		}
	}
	merged, err := json.Marshal(cur)
	if err != nil {
		return false
	}
	if got, free := lifecycle.FreeStandby(merged); free && got == unit {
		return false
	}
	var rec struct {
		Standby *struct {
			ClaimedAt float64 `json:"claimed_at"`
		} `json:"standby"`
	}
	return json.Unmarshal(merged, &rec) == nil && rec.Standby != nil && rec.Standby.ClaimedAt != 0
}

func isNullField(v json.RawMessage) bool {
	t := strings.TrimSpace(string(v))
	return t == "" || t == "null"
}

// standbyWrite tells the freezer what a write made of the record at key that held the free standby on before ("" none): one no
// longer free there is released (thawed) before the write is answered, and a free one is watched.
func (h *Session) standbyWrite(ctx context.Context, key, before string) {
	if h.Freezer == nil && h.ahead == nil {
		return
	}
	unit, free := "", false
	if stored, _, found, err := h.Store.Session(ctx, key); err == nil && found {
		unit, free = lifecycle.FreeStandby(stored)
	}
	h.ahead.standby(key, before != "", free)
	if h.Freezer == nil {
		return
	}
	if before != "" && (!free || unit != before) {
		_ = h.Freezer.Release(ctx, key, before) // not a claim (thawed before its write): an expiry or a stop goes on, logged
	}
	if free {
		h.Freezer.Watch(key, unit)
	}
}

// Merge is the core's own write of fields of a session record (down's `stop_by` and `ended`): as the service, projected as a
// _session merge is. It reports whether it wrote; expect makes it a compare-and-set.
func (h *Session) Merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error) {
	doc, err := withExpectedID(doc, expect)
	if err != nil {
		return false, err
	}
	wrote, _, err := h.merge(ctx, key, doc, fields, expect, []lifecycle.BoxState{lifecycle.BoxState(h.State)})
	return wrote, err
}

// withExpectedID is doc with the id of the record expect names: the store applies a merge only to the record whose id the
// document carries, so a write that is meant for one session (expect id) names it. A document that names another session is
// refused, not rewritten.
func withExpectedID(doc []byte, expect map[string]json.RawMessage) ([]byte, error) {
	want, ok := expect["id"]
	if !ok {
		return doc, nil
	}
	var m map[string]json.RawMessage
	if json.Unmarshal(doc, &m) != nil || m == nil {
		return nil, fmt.Errorf("%w: a merge document is a JSON object", errSessionUsage)
	}
	if have, named := m["id"]; named && string(have) != string(want) {
		return nil, fmt.Errorf("%w: the document names session %s, the merge is for %s", errSessionUsage, have, want)
	}
	m["id"] = want
	return json.Marshal(m)
}

// errSessionRunKey refuses a record whose keys spell `run` in another case. encoding/json matches struct keys
// case-insensitively (the last one wins), while the store and every reader use the exact key, so such a record could
// pass the owner check under one spelling and name another account's run under the other (REVIEW-1746b).
var errSessionRunKey = errors.New("_session: a record may name its run only under the exact key \"run\"")

// runOf is the run id a record's exact `run` key names, or "" (also for a record that is not a JSON object, or whose
// run is not a string: the store validates records elsewhere, and this check only resolves the run's owner).
func runOf(doc []byte) (string, error) {
	var m map[string]json.RawMessage
	if !jsonObject(doc, &m) {
		return "", nil
	}
	for key := range m {
		if key != "run" && strings.EqualFold(key, "run") {
			return "", errSessionRunKey
		}
	}
	var run string
	raw, ok := m["run"]
	if !ok || !jsonObject(raw, &run) || run == "" {
		return "", nil
	}
	return filepath.Base(run), nil
}

// jsonObject decodes data into v and reports whether it decoded.
func jsonObject(data []byte, v any) bool { return json.Unmarshal(data, v) == nil }

// over says a stored record's session is over: its state is ended or failed.
func over(doc []byte) bool {
	var d struct {
		State string `json:"state"`
	}
	return jsonObject(doc, &d) && (d.State == "ended" || d.State == "failed")
}

// listPageBytes bounds the records of one list reply, under the wire's frame cap: a long-lived box keeps hundreds.
const listPageBytes = wire.MaxFrame * 3 / 4

// A list in progress is kept for listTTL; at most listsKept at once, the oldest dropped first.
const (
	listsKept = 16
	listTTL   = time.Minute
)

// pendingList is the rest of one list: the records of its snapshot not sent yet, by key.
type pendingList struct {
	at   time.Time
	rest map[string]json.RawMessage
	keys []string // sorted
}

// list answers one page. The first call reads every record in one query, and the later pages come from that read, so a
// device that starts or a record that changes between two pages is never missed, doubled or mixed in. A live list leaves out
// the records whose state is ended or failed: a box keeps one per device name it ever used (lab 5: 1,001 records, 4.25 MB,
// 0.2 s a list, about 7 lists in every `up`), and most callers drop them at once.
func (h *Session) list(ctx context.Context, cursor string, live bool) (any, error) {
	if cursor == "" {
		all, err := h.Store.Sessions(ctx)
		if err != nil {
			return nil, err
		}
		if live {
			maps.DeleteFunc(all, func(_ string, doc json.RawMessage) bool { return over(doc) })
		}
		return h.page(&pendingList{at: time.Now(), rest: all, keys: slices.Sorted(maps.Keys(all))})
	}
	h.mu.Lock()
	pending := h.lists[cursor]
	delete(h.lists, cursor)
	h.mu.Unlock()
	if pending == nil || time.Since(pending.at) > listTTL {
		return map[string]any{"expired": true}, nil
	}
	return h.page(pending)
}

// page is as many of the pending records as fit one reply (always at least one); `next` is the cursor of the rest.
func (h *Session) page(p *pendingList) (any, error) {
	page, size, n := map[string]json.RawMessage{}, 0, 0
	for ; n < len(p.keys); n++ {
		key := p.keys[n]
		if size += len(key) + len(p.rest[key]) + 8; n > 0 && size > listPageBytes {
			break
		}
		page[key] = p.rest[key]
	}
	if p.keys = p.keys[n:]; len(p.keys) == 0 {
		return map[string]any{"sessions": page}, nil
	}
	var random [16]byte
	if _, err := rand.Read(random[:]); err != nil {
		return nil, fmt.Errorf("list cursor: %w", err)
	}
	cursor := hex.EncodeToString(random[:])
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.lists == nil {
		h.lists = map[string]*pendingList{}
	}
	for len(h.lists) >= listsKept {
		oldest, since := "", time.Time{}
		for k, v := range h.lists {
			if oldest == "" || v.at.Before(since) {
				oldest, since = k, v.at
			}
		}
		delete(h.lists, oldest)
	}
	h.lists[cursor] = p
	return map[string]any{"sessions": page, "next": cursor}, nil
}

func rawOrNull(doc []byte, found bool) json.RawMessage {
	if !found {
		return json.RawMessage("null")
	}
	return json.RawMessage(doc)
}

func parseExpect(text string) (map[string]json.RawMessage, error) {
	if text == "" {
		return map[string]json.RawMessage{}, nil
	}
	var expect map[string]json.RawMessage
	if json.Unmarshal([]byte(text), &expect) != nil {
		return nil, fmt.Errorf("%w: --expect is a JSON object", errSessionUsage)
	}
	return expect, nil
}

// keepRunCopy keeps the run's own copy of a session record (frostline_runs.mirror_session): the record minus the secrets file
// path, a document of the store under the run's id. `run show`, doctor and report read it after a later `up` has replaced the
// device's record. Advisory, like the mirror it replaces: a copy that cannot be kept is logged, not an error.
func (h *Session) keepRunCopy(ctx context.Context, doc []byte) {
	var m map[string]json.RawMessage
	if json.Unmarshal(doc, &m) != nil || m == nil {
		return
	}
	var run string
	if json.Unmarshal(m["run"], &run) != nil || run == "" {
		return
	}
	var secrets map[string]json.RawMessage
	if json.Unmarshal(m["secrets"], &secrets) == nil {
		delete(secrets, "file")
		m["secrets"], _ = json.Marshal(secrets)
	} else {
		delete(m, "secrets")
	}
	out, err := json.Marshal(m)
	if err != nil {
		return
	}
	name := filepath.Base(run)
	if run != filepath.Join(h.State, "runs", name) || h.Store.ValidRun(name) != nil {
		return
	}
	if err = h.Store.PutRunDoc(ctx, name, ports.RunSession, out); err != nil {
		slog.Warn("run copy of the session record not kept", "run", name, "err", err)
	}
}

// recentRuns is `run-recent N`: the copies of the session records of the N runs written last, newest first.
func (h *Session) recentRuns(ctx context.Context, count string) (any, error) {
	limit, err := strconv.Atoi(count)
	if err != nil || limit < 1 {
		return nil, fmt.Errorf("%w: run-recent takes a number of runs", errSessionUsage)
	}
	rows, err := h.Store.RecentRunDocs(ctx, ports.RunSession, limit)
	if err != nil {
		return nil, fmt.Errorf("recent runs: %w", err)
	}
	runs := make([]map[string]any, 0, len(rows))
	for _, row := range rows {
		runs = append(runs, map[string]any{"run": row.Run, "doc": json.RawMessage(row.Doc)})
	}
	return map[string]any{"runs": runs}, nil
}

// appList is `app-list`: what the registry knows of each app besides its files, by entry: {"by": ACCOUNT|null, "launch": {...}|null}.
// The Python `up` reads who may replay and save a recipe, and the stored recipe, from it.
func (h *Session) appList(ctx context.Context) (any, error) {
	records, err := h.Store.AppRecords(ctx)
	if err != nil {
		return nil, fmt.Errorf("app records: %w", err)
	}
	out := make(map[string]map[string]any, len(records))
	for entry, rec := range records {
		out[entry] = map[string]any{"by": rec.AddedBy, "launch": rawOrNull(rec.Launch, rec.Launch != nil)}
	}
	return map[string]any{"apps": out}, nil
}

// runCopies is `run-copies`: the copies that kept flow runs name as the build they ran on, which `up --state` can start once more. `gc`
// leaves them alone. A document it cannot read is an error: the caller must not take it for a run that names none.
func (h *Session) runCopies(ctx context.Context) (any, error) {
	docs, err := h.Store.FlowRunDocs(ctx)
	if err != nil {
		return nil, fmt.Errorf("flow runs: %w", err)
	}
	type runCopy struct {
		Dir     string `json:"dir"`
		Receipt string `json:"receipt_sha256"`
	}
	copies := []runCopy{}
	for _, doc := range docs {
		var run struct {
			Build runCopy `json:"build"`
		}
		if err = json.Unmarshal(doc, &run); err != nil {
			return nil, fmt.Errorf("flow runs: %w", err)
		}
		if run.Build.Dir != "" && !slices.Contains(copies, run.Build) {
			copies = append(copies, run.Build)
		}
	}
	return map[string]any{"copies": copies}, nil
}

// orNil is nil for an empty document: the record is cleared.
func orNil(doc []byte) []byte {
	if len(doc) == 0 {
		return nil
	}
	return doc
}

// Get is a session record as the store holds it, for the verbs that read and write one themselves.
func (h *Session) Get(ctx context.Context, key string) ([]byte, bool, error) {
	doc, _, found, err := h.Store.Session(ctx, key)
	return doc, found, err
}
