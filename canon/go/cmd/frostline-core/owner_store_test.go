package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
	"frostline/service/authz"
)

// A member reaches no ownership write or read through the core socket: authz refuses _owner (an underscore verb outside
// MEMBER_HIDDEN is an admin-only runtime command), and the handler refuses every person who is not in frostline-admin.
func TestMemberCannotChangeOwnership(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root is the service-side principal")
	}
	b := newBoxWith(t, true, time.Second, nil)
	b2 := newBoxWith(t, true, time.Second, map[string]service.Handler{"_owner": ownerHandler(b.owners, fixedAdmins{})})
	_, _, name := me(t)
	for _, args := range []string{
		`{"action":"set","kind":"device","name":"alice","owner":"` + name + `"}`,
		`{"action":"set","kind":"run","name":"r1","owner":"` + name + `"}`,
		`{"action":"clear","kind":"device","name":"alice"}`,
		`{"action":"get","kind":"device","name":"alice"}`,
		`{"action":"list","kind":"device"}`,
	} {
		r := roundTrip(t, b2.sock, call("_owner", "", args, nil))
		if r.exit == nil || r.exit.Code == 0 {
			t.Fatalf("member %s: %+v", args, r)
		}
	}
	if o, found, err := b.owners.Owner(t.Context(), sqlite.OwnerDevice, "alice"); err != nil || !found || o != "alice" {
		t.Fatalf("alice's device after member calls: %q %v %v", o, found, err)
	}
	if o, found, err := b.owners.Owner(t.Context(), sqlite.OwnerRun, "r1"); err != nil || found {
		t.Fatalf("run r1 after member calls: %q %v %v", o, found, err)
	}
}

// fixedAdmins is frostline-admin for a test: the accounts in it, and an error for an unreadable group database.
type fixedAdmins struct {
	err error
	in  []string
}

func (f fixedAdmins) InGroup(account, group string) (bool, error) {
	return group == authz.AdminGroup && slices.Contains(f.in, account), f.err
}

// The handler's rules for each role, with no MEMBER_HIDDEN in front: the service and root do everything; a
// frostline-admin (whether admitted as the installing admin or as a member) gets, lists and records only their own
// account; everyone else gets nothing. Refusals leave the store as it was.
func TestOwnerHandlerRoles(t *testing.T) {
	const get, list = `{"action":"get","kind":"run","name":"r1"}`, `{"action":"list","kind":"run"}`
	const setSelf = `{"action":"set","kind":"run","name":"r2","owner":"ada"}`
	const setTaken = `{"action":"set","kind":"run","name":"r1","owner":"ada"}`
	const setDevice = `{"action":"set","kind":"device","name":"d9","owner":"ada"}`
	setOther := `{"action":"set","kind":"run","name":"r1","owner":"mallory"}`
	every := []string{get, list, setSelf, setOther,
		`{"action":"set","kind":"device","name":"alice","owner":"alice"}`,
		`{"action":"set","kind":"run","name":"r1"}`,
		`{"action":"clear","kind":"run","name":"r1"}`,
		`{"action":"drop","kind":"run","name":"r1"}`,
		setTaken, setDevice,
	}
	box := append(slices.Clone(every[:5]), `{"action":"clear","kind":"run","name":"r1"}`, setTaken, setDevice)
	admins := fixedAdmins{in: []string{"ada"}}
	for _, tc := range []struct {
		name    string
		origin  wire.Origin
		facts   fixedAdmins
		allowed []string
		who     principal.Principal
		inner   bool
	}{
		{name: "service", who: principal.Principal{Account: "frostline", Role: principal.RoleService}, allowed: box},
		{name: "root", who: principal.Principal{Account: "root", Role: principal.RoleRoot}, allowed: box},
		{name: "installing admin in the group", who: principal.Principal{Account: "ada", Role: principal.RoleAdmin}, facts: admins,
			allowed: []string{get, list, setSelf}},
		{name: "second admin admitted as a member", who: principal.Principal{Account: "ada", Role: principal.RoleMember}, facts: admins,
			origin: wire.OriginCLI, allowed: []string{get, list, setSelf}},
		{name: "member", who: principal.Principal{Account: "mallory", Role: principal.RoleMember}, facts: admins},
		{name: "installing admin removed from the group", who: principal.Principal{Account: "mallory", Role: principal.RoleAdmin}, facts: admins},
		{name: "unreadable group file", who: principal.Principal{Account: "ada", Role: principal.RoleAdmin},
			facts: fixedAdmins{in: []string{"ada"}, err: errors.New("unreadable")}},
		{name: "no account", who: principal.Principal{Role: principal.RoleAdmin}, facts: fixedAdmins{in: []string{""}}},
		{name: "no role", who: principal.Principal{Account: "ada"}, facts: admins},
		{name: "admin through MCP", who: principal.Principal{Account: "ada", Role: principal.RoleAdmin}, facts: admins, origin: wire.OriginMCP},
		{name: "admin through serve", who: principal.Principal{Account: "ada", Role: principal.RoleAdmin}, facts: admins, origin: wire.OriginServe},
		{name: "admin's Code Mode inner call", who: principal.Principal{Account: "ada", Role: principal.RoleAdmin}, facts: admins, inner: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			for _, raw := range every {
				owners := testOwners(t)
				must(t, owners.SetOwner(t.Context(), sqlite.OwnerRun, "r1", "alice"))
				h := ownerHandler(owners, tc.facts)
				args, err := decoders(map[string]service.Handler{"_owner": h})["_owner"](json.RawMessage(raw))
				must(t, err)
				out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: tc.who, Origin: tc.origin, RunOwnerOnly: tc.inner}, Args: args})
				want := slices.Contains(tc.allowed, raw)
				if got := out.Code == 0 && out.Err == nil; got != want {
					t.Fatalf("%s: allowed %v, want %v (%+v)", raw, got, want, out.Err)
				}
				if want {
					continue
				}
				refusal := errOwnerCaller
				switch {
				case len(tc.allowed) == 0: // may not use _owner at all
				case raw == setTaken:
					refusal = errOwnerTaken
				case raw == setDevice:
					refusal = errOwnerRunsOnly
				default:
					refusal = errOwnerSelf
				}
				person := tc.who.Role != principal.RoleService && tc.who.Role != principal.RoleRoot // the box is refused only bad input
				if out.Err == nil || person && out.Err.Message != refusal.Error() {
					t.Fatalf("%s: refused with %+v, want %q", raw, out.Err, refusal)
				}
				if out.Result != nil {
					t.Fatalf("%s: a refusal answered %s", raw, out.Result)
				}
				rows, err := owners.Owners(t.Context(), sqlite.OwnerRun)
				must(t, err)
				devices, err := owners.Owners(t.Context(), sqlite.OwnerDevice)
				must(t, err)
				if !reflect.DeepEqual(rows, map[string]string{"r1": "alice"}) || len(devices) != 0 {
					t.Fatalf("%s: refused, but the store is now %v %v", raw, rows, devices)
				}
			}
		})
	}
}

// A frostline-admin's set never takes a record over (REVIEW-1703 finding 1) and claims runs only: the service and root
// alone record who owns a device. Claiming an unowned run, or one already theirs, is allowed.
func TestOwnerAdminSetNeverTakesOver(t *testing.T) {
	ada := principal.Principal{Account: "ada", Role: principal.RoleAdmin}
	for _, tc := range []struct {
		refusal error // nil = allowed
		name    string
		kind    sqlite.OwnerKind
		record  string
		before  string // "" = unowned
	}{
		{name: "run owned by alice", kind: sqlite.OwnerRun, record: "r1", before: "alice", refusal: errOwnerTaken},
		{name: "device owned by alice", kind: sqlite.OwnerDevice, record: "alice", before: "alice", refusal: errOwnerRunsOnly},
		{name: "unowned device", kind: sqlite.OwnerDevice, record: "d9", refusal: errOwnerRunsOnly},
		{name: "device already ada's", kind: sqlite.OwnerDevice, record: "ada", before: "ada", refusal: errOwnerRunsOnly},
		{name: "unowned run", kind: sqlite.OwnerRun, record: "r2"},
		{name: "run already ada's", kind: sqlite.OwnerRun, record: "r3", before: "ada"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			owners := testOwners(t)
			if tc.before != "" {
				must(t, owners.SetOwner(t.Context(), tc.kind, tc.record, tc.before))
			}
			h := ownerHandler(owners, fixedAdmins{in: []string{"ada"}})
			raw := `{"action":"set","kind":"` + string(tc.kind) + `","name":"` + tc.record + `","owner":"ada"}`
			args, err := decoders(map[string]service.Handler{"_owner": h})["_owner"](json.RawMessage(raw))
			must(t, err)
			out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: ada, Origin: wire.OriginCLI}, Args: args})
			after, _, err := owners.Owner(t.Context(), tc.kind, tc.record)
			must(t, err)
			want := "ada"
			if tc.refusal == nil {
				if out.Code != 0 || out.Err != nil {
					t.Fatalf("%s: refused: %+v", raw, out.Err)
				}
			} else {
				want = tc.before
				if out.Code == 0 || out.Err == nil || out.Err.Message != tc.refusal.Error() || out.Result != nil {
					t.Fatalf("%s: %+v, want the refusal %q", raw, out, tc.refusal)
				}
			}
			if after != want {
				t.Fatalf("%s: owner %q -> %q, want %q", raw, tc.before, after, want)
			}
		})
	}
	if msgs := []string{errOwnerCaller.Error(), errOwnerSelf.Error(), errOwnerRunsOnly.Error(), errOwnerTaken.Error()}; len(slices.Compact(slices.Sorted(slices.Values(msgs)))) != len(msgs) {
		t.Fatalf("refusal messages are not distinct: %q", msgs)
	}
}

// A store that cannot answer is an error for an admin's read, never "no owner".
func TestOwnerReadsFailClosed(t *testing.T) {
	owners := testOwners(t)
	must(t, owners.Close())
	h := ownerHandler(owners, fixedAdmins{in: []string{"ada"}})
	for _, raw := range []string{`{"action":"get","kind":"run","name":"r1"}`, `{"action":"list","kind":"run"}`} {
		args, err := decoders(map[string]service.Handler{"_owner": h})["_owner"](json.RawMessage(raw))
		must(t, err)
		out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "ada", Role: principal.RoleAdmin}}, Args: args})
		if out.Code == 0 || out.Err == nil || out.Result != nil {
			t.Fatalf("%s on a closed store: %+v", raw, out)
		}
	}
}

// The join between the two sides of the direct-caller route: Python's `up` from a CLI tree run by a person
// (up_effects.stage_launch records the caller as run owner) and the gates `look` and `down` read, over the core socket
// against the real handler, as the box's real peer admission sees that process. "restricted" is the same admin's CLI
// started under MCP, serve, Code Mode or a forced SSH command: the origin the CLI declares gets it refused. "member" lists
// the account as an admin for the server only, so authz.Hidden (which refuses a member before dispatch) lets the call
// through and the handler's own refusal is what the member meets.
func TestDirectCallerClaimReachesTheOwnerHandler(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root is the service-side principal")
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to exercise the direct caller")
	}
	stack, err := filepath.Abs("../../../stack")
	must(t, err)
	_, gid, account := me(t)
	for _, tc := range []struct {
		mode, handlerAdmins string
	}{{"admin", account}, {"restricted", account}, {"member", "someone-else"}} {
		t.Run(tc.mode, func(t *testing.T) {
			var handler atomic.Pointer[service.Handler] // set after the server starts; Python's calls order nothing for Go
			b := newBoxWith(t, true, time.Second, map[string]service.Handler{
				"_owner": func(ctx context.Context, c *service.Request) (service.Reply, error) { return (*handler.Load())(ctx, c) }})
			groups := func(name, admins string) string {
				path := filepath.Join(filepath.Dir(b.state), name)
				must(t, os.WriteFile(path, []byte("frostline-users:x:"+strconv.Itoa(int(gid))+":"+account+
					"\nfrostline-admin:x:4999:"+admins+"\n"), 0o600))
				return path
			}
			groups("group", account) // the server's file (newBoxWith)
			owned := ownerHandler(b.owners, hostfacts.Host{State: b.state, GroupFile: groups("handler-group", tc.handlerAdmins),
				PasswdFile: filepath.Join(filepath.Dir(b.state), "passwd")})
			handler.Store(&owned)
			must(t, b.owners.SetOwner(t.Context(), sqlite.OwnerRun, "their-run", "flb-someone-else"))
			dir := t.TempDir()
			cmd := exec.CommandContext(t.Context(), python, "-B", "testdata/owner_direct_caller.py", tc.mode, dir) //nolint:gosec // python3 and the repository fixture
			cmd.Env = append(slices.DeleteFunc(os.Environ(), func(e string) bool { return strings.HasPrefix(e, "SUDO_") }),
				"PYTHONPATH="+filepath.Join(stack, "tools"), "FROSTLINE_HOME="+stack, "FROSTLINE_STATE="+filepath.Join(dir, "state"),
				"TEST_CORE_SOCKET="+b.sock)
			if output, runErr := cmd.CombinedOutput(); runErr != nil {
				t.Fatalf("direct caller: %v\n%s", runErr, output)
			}
			rows, err := b.owners.Owners(t.Context(), sqlite.OwnerRun)
			must(t, err)
			want := map[string]string{"their-run": "flb-someone-else"}
			if tc.mode == "admin" {
				want["lab-run"] = account
			}
			devices, err := b.owners.Owners(t.Context(), sqlite.OwnerDevice)
			must(t, err)
			if !reflect.DeepEqual(devices, map[string]string{"alice": "alice"}) {
				t.Fatalf("device owners after the %s's calls: %v", tc.mode, devices)
			}
			if !reflect.DeepEqual(rows, want) {
				t.Fatalf("run owners after the %s's up: %v, want %v", tc.mode, rows, want)
			}
		})
	}
}

// The service account records, reads, lists and clears owners; malformed records are usage errors.
func TestServiceRecordsOwnership(t *testing.T) {
	owners := testOwners(t)
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{"_owner": ownerHandler(owners, fixedAdmins{})})
	result := func(args string, wantCode int) map[string]any {
		t.Helper()
		c := call("_owner", "", args, nil)
		c.Reply = "typed"
		r := roundTrip(t, b.sock, c)
		if r.exit == nil || r.exit.Code != wantCode {
			t.Fatalf("%s: %+v", args, r)
		}
		var out map[string]any
		if len(r.exit.Result) > 0 {
			must(t, json.Unmarshal(r.exit.Result, &out))
		}
		return out
	}
	result(`{"action":"set","kind":"device","name":"bob","owner":"bob"}`, 0)
	result(`{"action":"set","kind":"run","name":"agent-1-bob","owner":"bob"}`, 0)
	if got := result(`{"action":"get","kind":"device","name":"bob"}`, 0); got["owner"] != "bob" {
		t.Fatalf("get: %v", got)
	}
	if got := result(`{"action":"get","kind":"device","name":"carol"}`, 0); got["owner"] != nil {
		t.Fatalf("unowned: %v", got)
	}
	if got := result(`{"action":"list","kind":"run"}`, 0); !reflect.DeepEqual(got["owners"], map[string]any{"agent-1-bob": "bob"}) {
		t.Fatalf("list: %v", got)
	}
	result(`{"action":"clear","kind":"run","name":"agent-1-bob"}`, 0)
	for _, bad := range []string{
		`{"action":"set","kind":"device","name":"../bob","owner":"bob"}`,
		`{"action":"set","kind":"slot","name":"d1","owner":"bob"}`,
		`{"action":"set","kind":"device","name":"bob","owner":"b ob"}`,
		`{"action":"set","kind":"device","name":"bob"}`,
		`{"action":"drop","kind":"device","name":"bob"}`,
	} {
		result(bad, 2)
	}
}

func writeOwnerJSON(t *testing.T, dir, body string) string {
	t.Helper()
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "owner.json")
	must(t, os.WriteFile(path, []byte(body), 0o600))
	return path
}

// Upgrade: an older kit's owner.json records move into the store once, under each device's lock, and the files go. A
// file written after the import (a forgery from device code, or a rolled-back kit) is never read.
func TestUpgradeImportsOwnerJSONOnce(t *testing.T) {
	state := t.TempDir()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	devices := filepath.Join(state, "frostline-agent", "devices")
	alice := writeOwnerJSON(t, filepath.Join(devices, "alice"), `{"owner":"alice"}`)
	must(t, os.WriteFile(filepath.Join(devices, "alice", "LAUNCH.lock"), nil, 0o600))
	bob := writeOwnerJSON(t, filepath.Join(devices, "u1002-x"), `{"owner": "bob"}`+"\n")
	bad := writeOwnerJSON(t, filepath.Join(devices, "bad"), `{"owner":"../x"}`)
	run := writeOwnerJSON(t, filepath.Join(state, "runs", "agent-20261126T140131-1-bob"), `{"owner":"bob"}`)
	must(t, os.MkdirAll(filepath.Join(devices, "link"), 0o700))
	must(t, os.Symlink(alice, filepath.Join(devices, "link", "owner.json")))

	// A live up holds alice's lock: the import does not wait for it (the claim is already in the file).
	held, err := os.OpenFile(filepath.Join(devices, "alice", "LAUNCH.lock"), os.O_RDWR, 0) //nolint:gosec // the test's own temp tree
	must(t, err)
	must(t, syscall.Flock(int(held.Fd()), syscall.LOCK_EX)) //nolint:gosec // an fd
	store, err := openStateStore(t.Context(), state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	_ = held.Close()
	got, err := store.Owners(t.Context(), sqlite.OwnerDevice)
	must(t, err)
	if want := map[string]string{"alice": "alice", "u1002-x": "bob"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("imported devices %v, want %v", got, want)
	}
	if o, found, rerr := store.Owner(t.Context(), sqlite.OwnerRun, "agent-20261126T140131-1-bob"); rerr != nil || !found || o != "bob" {
		t.Fatalf("imported run owner %q %v %v", o, found, rerr)
	}
	for _, p := range []string{alice, bob, bad, run, filepath.Join(devices, "link", "owner.json")} {
		if _, lerr := os.Lstat(p); !os.IsNotExist(lerr) {
			t.Errorf("%s still there after the import: %v", p, lerr)
		}
	}
	must(t, store.Close())

	// After the import: a planted owner.json is never read, at the next start or by any owner question.
	writeOwnerJSON(t, filepath.Join(devices, "carol"), `{"owner":"mallory"}`)
	writeOwnerJSON(t, filepath.Join(devices, "alice"), `{"owner":"mallory"}`)
	store, err = openStateStore(t.Context(), state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	got, err = store.Owners(t.Context(), sqlite.OwnerDevice)
	must(t, err)
	if want := map[string]string{"alice": "alice", "u1002-x": "bob"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("devices after a planted file %v, want %v", got, want)
	}
}

// The store lives in STATE/control-socket (0700, the service's, hidden from device trees by nsguard).
func TestStateStoreIsServicePrivate(t *testing.T) {
	state := t.TempDir()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	path, err := stateStorePath(state, uid)
	must(t, err)
	if path != filepath.Join(state, "control-socket", "tap-state.sqlite") {
		t.Fatalf("store path %s", path)
	}
	must(t, os.Chmod(filepath.Dir(path), 0o755)) //nolint:gosec // exercise the refusal
	if _, err := stateStorePath(state, uid); err == nil {
		t.Fatal("a group- or world-readable control directory was accepted")
	}
}

// Rollback then upgrade (REVIEW-1663 blocker 2): alice owns d1, the kit rolls back to one that reads owner.json, bob
// starts d1 under it, and the next upgrade must give d1 to bob and refuse alice. The export writes the files the old kit
// reads and clears the rows and the import marker, so the re-import takes the files; a leftover file with no row is
// removed, not honoured.
func TestRollbackExportThenUpgradeKeepsTheOldKitsOwners(t *testing.T) {
	state := t.TempDir()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	devices := filepath.Join(state, "frostline-agent", "devices")
	runs := filepath.Join(state, "runs")
	must(t, os.MkdirAll(filepath.Join(devices, "d1"), 0o700))
	must(t, os.MkdirAll(filepath.Join(devices, "d2"), 0o700))
	must(t, os.MkdirAll(filepath.Join(runs, "r1"), 0o700))
	ctx := t.Context()
	store, err := openStateStore(ctx, state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	// d3 has no row but a file (planted after the import): the new kit never read it, the old kit must not either.
	stale := writeOwnerJSON(t, filepath.Join(devices, "d3"), `{"owner":"mallory"}`)
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "d1", "alice"))
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "d2", "alice"))
	must(t, store.SetOwner(ctx, sqlite.OwnerRun, "r1", "alice"))
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "gone", "alice")) // no directory: nothing to write
	must(t, store.Close())

	// The rollback: export, as the installer runs it.
	must(t, ownersCommand([]string{"export", "--state", state}))
	for path, want := range map[string]string{
		filepath.Join(devices, "d1", "owner.json"): "alice", filepath.Join(devices, "d2", "owner.json"): "alice",
		filepath.Join(runs, "r1", "owner.json"): "alice",
	} {
		b, rerr := os.ReadFile(path) //nolint:gosec // the test's temp tree
		var rec struct{ Owner string }
		if rerr != nil || json.Unmarshal(b, &rec) != nil || rec.Owner != want {
			t.Fatalf("%s: %q %v, want owner %s", path, b, rerr, want)
		}
	}
	if _, lerr := os.Lstat(stale); !os.IsNotExist(lerr) {
		t.Fatalf("stale owner.json without a row survived the export: %v", lerr)
	}
	store, err = sqlite.Open(ctx, filepath.Join(state, "control-socket", "tap-state.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	if rows, oerr := store.Owners(ctx, sqlite.OwnerDevice); oerr != nil || len(rows) != 0 {
		t.Fatalf("device rows after the export: %v %v", rows, oerr)
	}
	if done, derr := store.LegacyOwnersImported(ctx); derr != nil || done {
		t.Fatalf("import marker after the export: %v %v", done, derr)
	}
	must(t, store.Close())

	// The old kit runs: bob starts d1 (his `up` replaces the file).
	writeOwnerJSON(t, filepath.Join(devices, "d1"), `{"owner":"bob"}`+"\n")

	// A second export (an interrupted install rerun, REVIEW-1663-r2) finds no import marker: it must leave every file.
	must(t, ownersCommand([]string{"export", "--state", state}))
	for path, want := range map[string]string{
		filepath.Join(devices, "d1", "owner.json"): "bob", filepath.Join(devices, "d2", "owner.json"): "alice",
		filepath.Join(runs, "r1", "owner.json"): "alice",
	} {
		b, rerr := os.ReadFile(path) //nolint:gosec // the test's temp tree
		var rec struct{ Owner string }
		if rerr != nil || json.Unmarshal(b, &rec) != nil || rec.Owner != want {
			t.Fatalf("after a second export %s: %q %v, want owner %s", path, b, rerr, want)
		}
	}

	// The upgrade: the new kit starts and imports the files. The file wins.
	store, err = openStateStore(ctx, state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	got, err := store.Owners(ctx, sqlite.OwnerDevice)
	must(t, err)
	if want := map[string]string{"d1": "bob", "d2": "alice"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("devices after the re-import %v, want %v", got, want)
	}
	for _, c := range []struct{ who, device string }{{"alice", "d1"}, {"bob", "d1"}} {
		o, found, oerr := store.DeviceOwner(ctx, c.device)
		if oerr != nil || !found || (o == c.who) != (c.who == "bob") {
			t.Fatalf("%s on %s: owner %q %v %v", c.who, c.device, o, found, oerr)
		}
	}
	if o, found, oerr := store.Owner(ctx, sqlite.OwnerRun, "r1"); oerr != nil || !found || o != "alice" {
		t.Fatalf("run r1 after the re-import: %q %v %v", o, found, oerr)
	}
}

// An export with no store creates none and removes nothing (this kit's core never started, then a rollback).
func TestRollbackExportWithoutAStoreLeavesTheFiles(t *testing.T) {
	state := t.TempDir()
	d1 := filepath.Join(state, "frostline-agent", "devices", "d1")
	file := writeOwnerJSON(t, d1, `{"owner":"bob"}`+"\n")
	must(t, ownersCommand([]string{"export", "--state", state}))
	if b, err := os.ReadFile(file); err != nil || !strings.Contains(string(b), "bob") { //nolint:gosec // the test's temp tree
		t.Fatalf("owner.json after an export without a store: %q %v", b, err)
	}
	if _, err := os.Lstat(filepath.Join(state, "control-socket", "tap-state.sqlite")); !os.IsNotExist(err) {
		t.Fatalf("export created a store: %v", err)
	}
}

// An export that cannot write leaves the rows and the marker where they were (the installer aborts the rollback).
func TestRollbackExportFailureKeepsTheStore(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root writes into a read-only directory")
	}
	state := t.TempDir()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	d1 := filepath.Join(state, "frostline-agent", "devices", "d1")
	must(t, os.MkdirAll(d1, 0o700))
	ctx := t.Context()
	store, err := openStateStore(ctx, state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "d1", "alice"))
	must(t, os.Chmod(d1, 0o500))                  //nolint:gosec // the test's own temp tree: a directory the export cannot write
	t.Cleanup(func() { _ = os.Chmod(d1, 0o700) }) //nolint:gosec // restored so the temp tree can be removed
	if _, err := exportOwners(ctx, store, state); err == nil {
		t.Fatal("export into an unwritable device directory succeeded")
	}
	if o, found, oerr := store.DeviceOwner(ctx, "d1"); oerr != nil || !found || o != "alice" {
		t.Fatalf("row after a failed export: %q %v %v", o, found, oerr)
	}
	if done, derr := store.LegacyOwnersImported(ctx); derr != nil || !done {
		t.Fatalf("marker after a failed export: %v %v", done, derr)
	}
}
