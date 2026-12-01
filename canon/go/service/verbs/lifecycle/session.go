// Package lifecycleverbs holds the verb handlers of the device lifecycle family: the internal verb _session today, up, down,
// ps, devices and apps as they flip to Go.
package lifecycleverbs

import (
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
	"frostline/service/authz"
)

// Store is the session API of the core's state store (adapters/sqlite): the only authority for a device's session
// record and a run's boot record (W2-lifecycle design 2.1; root ruling 11-26 "one state store").
type Store interface {
	Session(ctx context.Context, key string) ([]byte, int64, bool, error)
	PutSession(ctx context.Context, key string, doc []byte, gone func(stored []byte) bool, box ...lifecycle.BoxState) (int64, error)
	MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
		box ...lifecycle.BoxState) (bool, int64, error)
	// Sessions is every record, read at one moment.
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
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
	// IsRecordError reports a refusal of a malformed key, run id or document (a usage error, not a store failure).
	IsRecordError(err error) bool
	// ValidRun reports whether run is a run id a record can name.
	ValidRun(run string) error
}

// Session serves _session.
type Session struct {
	Store Store
	// DirectAdmin reports a frostline-admin calling from their own shell (the lab and dev route).
	DirectAdmin func(*service.Request) bool
	// Gone reports whether a stored record that is not over is dead all the same (service.Judge), so a new session may
	// replace it.
	Gone  func(stored []byte) bool
	lists map[string]*pendingList // the unsent pages of lists in progress, by cursor
	// State is the state folder: runs/ID under it receives the projections.
	State string
	mu    sync.Mutex // guards lists
}

var (
	// errSessionCaller: the caller may not use _session at all.
	errSessionCaller = errors.New("_session is for the Frostline service and " + authz.AdminGroup + " only")
	// errSessionOwner: a person's write never touches what another account owns.
	errSessionOwner = errors.New("_session: owned by another account (an admin's direct shell reads every record and writes only their own)")
)

// soloKey is the store key of the solo session, which no device record owns.
const soloKey = "@solo"

var errSessionUsage = errors.New("usage: _session get|put|merge|list DEVICE [--doc JSON] [--fields JSON] [--expect JSON] | _session boot-put|boot-get|run-get RUN [--doc JSON] | _session run-recent N | _session app-list | _session app-launch-put ENTRY [--doc JSON]")

// Native is _session, ready to register. A put or a merge converges (a replace; a compare-and-set that a repeat finds already
// done), and a get or a list reads.
func (h *Session) Native() service.Native {
	return service.Native{Name: "_session", Handle: h.Handle, Repeat: service.Converges, Gate: service.GrantRequired}
}

// Handle serves the internal verb _session, the only way the Python CLI reads or writes a session record:
//
//	_session get DEVICE                  → {"doc": {...}|null, "rev": N}
//	_session put DEVICE --doc D          → {"wrote": true, "rev": N}      replace
//	_session merge DEVICE --doc D --fields F [--expect E]  → {"wrote": bool, "rev": N}   compare-and-set merge
//	_session list [CURSOR]               → {"sessions": {DEVICE: doc}, "next": CURSOR?} one reply-sized page of one
//	                                       snapshot, or {"expired": true}: the snapshot is gone, list again
//	_session boot-put RUN --doc D        → {"wrote": true}
//	_session boot-get RUN                → {"doc": {...}|null}
//	_session run-get RUN                 → {"doc": {...}|null}          the run's own copy of its session record
//	_session run-recent N                → {"runs": [{"run": ID, "doc": {...}}]}   the N runs written last, newest first
//	_session app-list                    → {"apps": {ENTRY: {"by": ACCOUNT|null, "launch": {...}|null}}}   the registry's records
//	_session app-launch-put ENTRY --doc D → {"wrote": true}              replace an app's stored launch recipe (no doc clears it)
//
// DEVICE is a device name or "@solo". The service account, root and a frostline-admin's direct shell may call it
// (directAdmin: the lab and dev route runs the CLI as that admin); members and restricted origins are refused. That admin
// reads every record (ps, devices and doctor need it) and writes under _owner's rule (mayWrite). After a put or a merge the core
// keeps the run's own copy of the record (run-get, run-recent): `run show`, report and doctor read it, never as authority.
func (h *Session) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	box := c.Box()
	if !box && !h.DirectAdmin(c) {
		return refusal(wire.CodeDenied, errSessionCaller), nil
	}
	args, ok := service.TypedArguments(c.Args).(*schema.InternalSessionArgs)
	if !ok || args.Action == nil {
		return refusal(wire.CodeUsage, errSessionUsage), nil
	}
	key := deref(args.Device)
	if !box {
		switch err := h.mayWrite(ctx, c.Principal.Account, *args.Action, key, []byte(deref(args.Doc))); {
		case err == nil:
		case errors.Is(err, errSessionOwner):
			return refusal(wire.CodeDenied, err), nil
		case h.Store.IsRecordError(err):
			return refusal(wire.CodeUsage, err), nil
		default:
			return refusal(wire.CodeDeviceFailure, err), nil
		}
	}
	var own []lifecycle.BoxState
	if box {
		own = []lifecycle.BoxState{lifecycle.BoxState(h.State)}
	}
	result, err := h.run(ctx, *args.Action, key, args, own)
	if h.Store.IsRecordError(err) || errors.Is(err, errSessionUsage) {
		return refusal(wire.CodeUsage, err), nil
	}
	var illegal *lifecycle.TransitionError
	if errors.As(err, &illegal) {
		return transitionRefusal(illegal), nil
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
		return map[string]any{"doc": rawOrNull(got, found), "rev": rev}, nil
	case "put":
		rev, err := store.PutSession(ctx, key, doc, h.Gone, own...)
		if err != nil {
			return nil, err
		}
		h.keepRunCopy(ctx, doc)
		return map[string]any{"wrote": true, "rev": rev}, nil
	case "merge":
		var fields []string
		if json.Unmarshal([]byte(deref(args.Fields)), &fields) != nil {
			return nil, fmt.Errorf("%w: --fields is a JSON list of names", errSessionUsage)
		}
		wrote, rev, err := h.merge(ctx, key, doc, fields, expect, own)
		if err != nil {
			return nil, err
		}
		return map[string]any{"wrote": wrote, "rev": rev}, nil
	case "list":
		return h.list(ctx, key)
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
	case "app-launch-put":
		if err := store.PutAppLaunch(ctx, key, orNil(doc)); err != nil {
			return nil, err
		}
		return map[string]any{"wrote": true}, nil
	}
	return nil, errSessionUsage
}

// Changed is closed at the next change to the session record at key: what a wait on a record reads it again on.
func (h *Session) Changed(key string) <-chan struct{} { return h.Store.SessionsChanged(key) }

// merge is a compare-and-set merge of the record at key, projected to its run folder when it wrote.
func (h *Session) merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage, own []lifecycle.BoxState) (bool, int64, error) {
	wrote, rev, err := h.Store.MergeSession(ctx, key, doc, fields, expect, own...)
	if err != nil {
		return false, 0, err
	}
	if wrote {
		if merged, _, found, gerr := h.Store.Session(ctx, key); gerr == nil && found {
			h.keepRunCopy(ctx, merged)
		}
	}
	return wrote, rev, nil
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

// mayWrite holds a person's write to _owner's rule (root ruling on REVIEW-1746): never a device another account owns, nor
// a record, boot record or run mirror of a run another account owns, whether the stored record names it or the write does.
func (h *Session) mayWrite(ctx context.Context, account, action, key string, doc []byte) error {
	var runs []string
	var device string
	switch action {
	case "app-launch-put":
		return h.mayWriteRecipe(ctx, account, key, doc)
	case "boot-put":
		runs = []string{key}
	case "put", "merge":
		stored, _, found, err := h.Store.Session(ctx, key)
		if err != nil {
			return err
		}
		if found {
			storedRun, runErr := runOf(stored)
			if runErr != nil {
				return runErr
			}
			runs = append(runs, storedRun)
		}
		docRun, runErr := runOf(doc)
		if runErr != nil {
			return runErr
		}
		runs = append(runs, docRun)
		if key != soloKey {
			device = key
		}
	default:
		return nil
	}
	check := func(name string, ownerOf func(context.Context, string) (string, bool, error)) error {
		if name == "" {
			return nil
		}
		owner, found, err := ownerOf(ctx, name)
		if err != nil {
			return err
		}
		if found && owner != account {
			return errSessionOwner
		}
		return nil
	}
	if err := check(device, h.Store.DeviceOwner); err != nil {
		return err
	}
	for _, run := range runs {
		if err := check(run, h.Store.RunOwner); err != nil {
			return err
		}
	}
	return nil
}

// mayWriteRecipe holds a person's write of an app's launch recipe to the registry's rule: the account's own `OWNER/NAME`, or a shared
// app that account added, and a recipe marked as that account's (the service's own calls are not asked: Python has already
// checked recipe_allowed).
func (h *Session) mayWriteRecipe(ctx context.Context, account, entry string, doc []byte) error {
	owner, _, namespaced := strings.Cut(entry, "/")
	if !namespaced {
		records, err := h.Store.AppRecords(ctx)
		if err != nil {
			return err
		}
		by := records[entry].AddedBy
		if by == nil {
			return errSessionApp
		}
		owner = *by
	}
	if owner != account {
		return errSessionApp
	}
	var recipe struct {
		Recipe map[string]json.RawMessage `json:"recipe"`
	}
	if len(doc) > 0 && json.Unmarshal(doc, &recipe) == nil {
		if mark, ok := recipe.Recipe["_owner"]; ok && string(mark) != strconv.Quote(account) {
			return errSessionApp
		}
	}
	return nil
}

var errSessionApp = errors.New("_session: an app's launch recipe is its adder's (an admin's direct shell writes only their own)")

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
// device that starts or a record that changes between two pages is never missed, doubled or mixed in.
func (h *Session) list(ctx context.Context, cursor string) (any, error) {
	if cursor == "" {
		all, err := h.Store.Sessions(ctx)
		if err != nil {
			return nil, err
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
