// Package lifecycleverbs holds the verb handlers of the device lifecycle family: the internal verb _session today, up, down,
// ps, devices and apps as they flip to Go.
package lifecycleverbs

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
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
	// DeviceOwner and RunOwner are the ownership store's two questions.
	DeviceOwner(ctx context.Context, device string) (string, bool, error)
	RunOwner(ctx context.Context, run string) (string, bool, error)
	PutBoot(ctx context.Context, run string, doc []byte) error
	Boot(ctx context.Context, run string) ([]byte, bool, error)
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

var errSessionUsage = errors.New("usage: _session get|put|merge|list DEVICE [--doc JSON] [--fields JSON] [--expect JSON] | _session boot-put|boot-get RUN [--doc JSON]")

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
//
// DEVICE is a device name or "@solo". The service account, root and a frostline-admin's direct shell may call it
// (directAdmin: the lab and dev route runs the CLI as that admin); members and restricted origins are refused. That admin
// reads every record (ps, devices and doctor need it) and writes under _owner's rule (mayWrite). The core
// writes RUN/session.json and RUN/boot.json after a put, merge or boot-put as projections for `run show`, report and doctor:
// never read back as authority.
func (h *Session) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	box := c.Principal.Role == principal.RoleService || c.Principal.Role == principal.RoleRoot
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
	exit := 2
	if code == wire.CodeDeviceFailure {
		exit = 20
	}
	return service.Reply{Code: exit, Err: &wire.Error{Code: code, Message: err.Error(), Effect: wire.EffectNone}}
}

// transitionRefusal is the typed reply to a state change domain/lifecycle refuses: nothing was written. The session the
// caller meant has moved on, so the code is stale_session; the data names the change.
func transitionRefusal(e *lifecycle.TransitionError) service.Reply {
	data, err := json.Marshal(map[string]string{"from": e.From, "to": e.To})
	if err != nil {
		data = nil
	}
	return service.Reply{Code: 20, Err: &wire.Error{Code: wire.CodeStaleSession, Message: e.Error(), Effect: wire.EffectNone, Data: data}}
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
		h.projectSession(doc)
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
		var pretty bytes.Buffer
		if json.Indent(&pretty, doc, "", " ") == nil {
			h.projectRunFile(key, "boot.json", pretty.Bytes())
		}
		return map[string]any{"wrote": true}, nil
	case "boot-get":
		got, found, err := store.Boot(ctx, key)
		if err != nil {
			return nil, err
		}
		return map[string]any{"doc": rawOrNull(got, found)}, nil
	}
	return nil, errSessionUsage
}

// merge is a compare-and-set merge of the record at key, projected to its run folder when it wrote.
func (h *Session) merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage, own []lifecycle.BoxState) (bool, int64, error) {
	wrote, rev, err := h.Store.MergeSession(ctx, key, doc, fields, expect, own...)
	if err != nil {
		return false, 0, err
	}
	if wrote {
		if merged, _, found, gerr := h.Store.Session(ctx, key); gerr == nil && found {
			h.projectSession(merged)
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

// projectSession writes the run mirror RUN/session.json for a session record (frostline_runs.mirror_session): the record
// minus the secrets file path. Advisory, like the mirror it replaces: a run that is gone or not writable is logged, not an error.
func (h *Session) projectSession(doc []byte) {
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
	out, err := json.MarshalIndent(m, "", " ")
	if err != nil {
		return
	}
	if name := filepath.Base(run); run == filepath.Join(h.State, "runs", name) {
		h.projectRunFile(name, "session.json", out)
	}
}

// projectRunFile atomically writes runs/RUN/NAME under the state root, never through a link out of it.
func (h *Session) projectRunFile(run, name string, body []byte) {
	if h.Store.ValidRun(run) != nil {
		return
	}
	root, err := os.OpenRoot(h.State)
	if err != nil {
		slog.Warn("run projection skipped", "run", run, "file", name, "err", err)
		return
	}
	defer func() { _ = root.Close() }()
	dir := filepath.Join("runs", run)
	if info, serr := root.Lstat(dir); serr != nil || !info.IsDir() {
		return
	}
	tmp := filepath.Join(dir, "."+name+"."+strconv.Itoa(os.Getpid()))
	f, err := root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o644)
	if err == nil {
		_, werr := f.Write(append(body, '\n'))
		err = errors.Join(werr, f.Close())
		if err == nil {
			err = root.Rename(tmp, filepath.Join(dir, name))
		}
		if err != nil {
			_ = root.Remove(tmp)
		}
	}
	if err != nil {
		slog.Warn("run projection not written", "run", run, "file", name, "err", err)
	}
}

// Get is a session record as the store holds it, for the verbs that read and write one themselves.
func (h *Session) Get(ctx context.Context, key string) ([]byte, bool, error) {
	doc, _, found, err := h.Store.Session(ctx, key)
	return doc, found, err
}
