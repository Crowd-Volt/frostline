package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/legacy"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	"frostline/service/calllog"
)

// box is a service on a temp socket, composed from the real adapters, with a shell script standing in for the Python CLI.
type box struct {
	reads  *countingPolicy // every read of the caller policy
	srv    *service.Server
	served chan error
	owners *sqlite.Store // the box's ownership store
	sock   string
	state  string
}

// testOwners opens a state store in a fresh directory: the core's ownership authority for a test.
func testOwners(t *testing.T) *sqlite.Store {
	t.Helper()
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	return store
}

// seedSession records a session document in the store, the way the Python CLI's `_session put` does.
func seedSession(t *testing.T, store *sqlite.Store, key string, doc []byte) {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(doc, &m); err != nil || m == nil {
		t.Fatal("not a record", err)
	}
	// A record begins as an up publishes it and reaches the wanted state by legal changes, like any other. A test that
	// rewrites its fixture starts from another session first.
	if _, err := store.PutSession(t.Context(), key, []byte(`{"id":"fixture-reset","state":"booting"}`),
		func([]byte) bool { return true }); err != nil {
		t.Fatal(err)
	}
	want, _ := m["state"].(string)
	m["state"] = "booting"
	first, err := json.Marshal(m)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.PutSession(t.Context(), key, first, func([]byte) bool { return true }); err != nil {
		t.Fatal(err)
	}
	steps := []string{want}
	if want == "" {
		steps = []string{"booting"}
	}
	if want == "relaunching" {
		steps = []string{"ready", want}
	}
	for _, state := range steps {
		next, err := json.Marshal(map[string]any{"id": m["id"], "state": state})
		if err != nil {
			t.Fatal(err)
		}
		if wrote, _, err := store.MergeSession(t.Context(), key, next, []string{"state"}, nil); err != nil || !wrote {
			t.Fatal("seed", state, wrote, err)
		}
	}
}

// stateStores maps a test's state folder to the session store its fixture seeded.
var stateStores sync.Map

// stateStore is the session store of state, created on first use.
func stateStore(t *testing.T, state string) *sqlite.Store {
	t.Helper()
	if store, ok := stateStores.Load(state); ok {
		return store.(*sqlite.Store) //nolint:forcetypeassert // only this function stores here
	}
	store := testOwners(t)
	stateStores.Store(state, store)
	return store
}

// seedSolo records the solo session of state.
func seedSolo(t *testing.T, state string, doc []byte) {
	t.Helper()
	seedSession(t, stateStore(t, state), sqlite.SoloSession, doc)
}

// countingPolicy counts the reads of a policy source.
type countingPolicy struct {
	p local.PolicySource
	n atomic.Int64
}

func (c *countingPolicy) Current() (local.Policy, error) {
	c.n.Add(1)
	return c.p.Current()
}

const fakeCLI = `#!/bin/sh
case "$*" in
  *sleep*) trap 'exit 130' INT; sleep 30 & wait ;;
esac
echo "argv:$*"
echo "user:${SUDO_USER:-none}"
exit 3
`

func u32(v uint32) *uint32 { return &v }

func me(t *testing.T) (uint32, uint32, string) {
	u, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	uid, _ := strconv.ParseUint(u.Uid, 10, 32)
	gid, _ := strconv.ParseUint(u.Gid, 10, 32)
	return uint32(uid), uint32(gid), u.Username //nolint:gosec // parsed as 32-bit
}

// newBox: team mode puts the test's own account in frostline-users (by its primary group, which the live database and
// the kernel both report) beside alice, who owns device "alice"; otherwise the test's account is the service user.
func newBox(t *testing.T, team bool, drain time.Duration) *box {
	t.Helper()
	return newBoxWith(t, team, drain, nil)
}

// newBoxWith makes the verbs in native Go verbs served by the given handlers.
func newBoxWith(t *testing.T, team bool, drain time.Duration, native map[string]service.Handler) *box {
	t.Helper()
	return newBoxLate(t, team, drain, native, nil)
}

// newBoxLate also registers late read handlers (service.Config.LateReadHandlers); their verbs are Go verbs too.
func newBoxLate(t *testing.T, team bool, drain time.Duration, native, late map[string]service.Handler) *box {
	t.Helper()
	return newBoxPark(t, team, drain, native, late, nil, nil)
}

// newBoxPark also sets service.Config.Park, the hook that stores a remote call's large output, and Release, which hears
// of the parked blobs a call announced when it ends.
func newBoxPark(t *testing.T, team bool, drain time.Duration, native, late map[string]service.Handler,
	park func(context.Context, local.Principal, int64, *os.File) (string, error), release func(local.Principal, []string),
) *box {
	t.Helper()
	dir := t.TempDir()
	uid, gid, name := me(t)
	cli := filepath.Join(dir, "frostline")
	must(t, writeExec(cli, []byte(fakeCLI), 0o700))
	state := filepath.Join(dir, "state")
	must(t, os.MkdirAll(filepath.Join(state, "frostline-agent", "devices", "alice"), 0o700))
	owners := testOwners(t)
	must(t, owners.SetOwner(t.Context(), sqlite.OwnerDevice, "alice", "alice"))
	group := filepath.Join(dir, "group")
	passwd := filepath.Join(dir, "passwd")
	g := ""
	if team {
		g = "frostline-users:x:" + strconv.Itoa(int(gid)) + ":alice," + name + "\nfrostline-admin:x:4999:\n"
	}
	must(t, os.WriteFile(group, []byte(g), 0o600))
	must(t, os.WriteFile(passwd, []byte(name+":x:"+strconv.Itoa(int(uid))+":"+strconv.Itoa(int(gid))+"::/:/bin/sh\nalice:x:5001:5001::/:/bin/sh\n"), 0o600))
	pol := local.Policy{SvcUID: uid}
	if team {
		pol = local.Policy{SvcUID: 4242, UsersGID: u32(gid)}
	}
	rows := []service.Verb{
		{Name: "add", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "exempt", SharedBox: "member"}},
		{Name: "up", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "relaunch", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "flow", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "push-file", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "forward", Impl: service.ImplLegacy},
		{Name: "tap", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "look", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "screenshot", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "_supervise", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "runtime/admin"}},
		{Name: "mcp", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "exempt", SharedBox: "member", Stdin: true}},
		{Name: "status", Impl: service.ImplLegacy, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
	}
	for i := range rows {
		if native[rows[i].Name] != nil || late[rows[i].Name] != nil {
			rows[i].Impl = service.ImplGo
		}
	}
	for _, internal := range []string{"_blob", "_owner", "_session", "_enroll"} { // the production rows: impl go
		if native[internal] == nil {
			continue
		}
		prod, err := service.ManifestFromSchema(catalog())
		if err != nil || prod == nil {
			t.Fatalf("catalog manifest: %v", err)
		}
		row, ok := prod.Lookup(internal)
		if !ok {
			t.Fatalf("no %s row in the catalog", internal)
		}
		rows = append(rows, row)
	}
	verbs := service.NewManifest(rows, nil)
	keep, err := service.ParseEnvKeep([]byte(`["FROSTLINE_DEVICE","FROSTLINE_CHILD_ENV_*","NO_COLOR"]`))
	must(t, err)
	runner := &legacy.Runner{Wrapper: cli, Home: dir, State: state, SvcName: name, SvcHome: dir, RuntimeDir: "/run/user/0"}
	reads := &countingPolicy{p: local.StaticPolicy(pol)}
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: runner, owners: owners}
	bridge.archives.sessions = owners
	bridge.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	srv, err := service.NewServer(&service.Config{Policies: reads, Accounts: local.SystemAccounts(), Verbs: verbs,
		Decoders: decoders(native, late), Facts: hostfacts.Host{State: state, GroupFile: group, PasswdFile: passwd, Owners: owners},
		Legacy: bridge, EnvKeep: keep, DrainCap: drain, Handlers: native, LateReadHandlers: late, Park: park, Release: release,
		CallLog: calllog.New(hostfacts.RunCalls{Sessions: owners, State: state, UID: uid})})
	if err != nil || srv == nil {
		t.Fatalf("new server: %v", err)
	}
	sock := shortSocket(t)
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	must(t, err)
	must(t, local.PassSenders(l))
	must(t, os.Chmod(sock, 0o666)) //nolint:gosec // the socket unit's SocketMode
	must(t, srv.Step(service.EvOpened))
	must(t, srv.Step(service.EvProbed))
	b := &box{reads: reads, srv: srv, sock: sock, state: state, owners: owners, served: make(chan error, 1)}
	go func() { b.served <- srv.Serve(l) }()
	t.Cleanup(func() {
		if srv.State() != service.Stopped {
			srv.Stop()
		}
		_ = l.Close()
	})
	return b
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

type reply struct {
	exit     *wire.Exit
	out      string
	errText  string
	accepted bool
}

func dial(t *testing.T, sock string) *wire.Conn {
	t.Helper()
	c, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: sock, Net: "unix"})
	must(t, err)
	w := wire.NewClientConn(c)
	t.Cleanup(func() { _ = w.Close() })
	must(t, w.SetReadDeadline(time.Now().Add(20*time.Second)))
	return w
}

func call(verb, device, args string, env map[string]string) wire.Call {
	return wire.Call{V: 1, ID: "t1", Verb: wire.VerbName(verb), Args: json.RawMessage(args), Device: wire.DeviceID(device), Reply: wire.ReplyText,
		Output: wire.OutputJSON, Env: env, Cwd: "/"}
}

func collect(t *testing.T, w *wire.Conn) reply {
	t.Helper()
	var r reply
	for {
		f, files, err := w.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			return r
		}
		switch v := f.(type) {
		case wire.Accepted:
			r.accepted = true
		case wire.Out:
			r.out += string(v.B64)
		case wire.Err:
			r.errText += string(v.B64)
		case wire.Exit:
			r.exit = &v
		default:
		}
	}
}

func roundTrip(t *testing.T, sock string, c wire.Call) reply { //nolint:gocritic // a test helper
	t.Helper()
	w := dial(t, sock)
	must(t, w.Send(c))
	return collect(t, w)
}

func TestLegacyTapThroughTheService(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	r := roundTrip(t, b.sock, call("tap", "d1", `{"x":10,"y":20.5,"hold":600}`, map[string]string{"NO_COLOR": "1"}))
	if r.exit == nil || r.exit.Code != 3 || !r.accepted {
		t.Fatalf("%+v", r)
	}
	if r.out != "argv:--device d1 tap --hold=600 10 20.5\nuser:none\n" {
		t.Fatalf("%q", r.out)
	}
	if r.exit.Timing.DispatchNS <= 0 {
		t.Fatalf("%+v", r.exit.Timing)
	}
}

func TestThreatModel(t *testing.T) {
	t.Parallel()
	b := newBox(t, true, time.Second)
	_, _, name := me(t)
	t.Run("a member's call carries the member's identity to the CLI", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("tap", "", `{}`, nil))
		if r.exit == nil || !strings.Contains(r.out, "user:"+name+"\n") {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("another member's device is refused", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("tap", "alice", `{"x":1,"y":2}`, nil))
		if r.exit == nil || r.exit.Code != 2 || r.exit.Error.Code != wire.CodeDenied || r.accepted {
			t.Fatalf("%+v", r)
		}
		// the JSON refusal is the call's output, on stdout as the CLI prints it: a script's caller reads no other stream
		if !strings.Contains(r.out, `"error":"permission"`) || !strings.Contains(r.out, "device alice (it belongs to alice) is not yours") {
			t.Fatalf("stdout %q stderr %q", r.out, r.errText)
		}
	})
	t.Run("another member's screen is refused", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("look", "alice", `{}`, nil))
		if r.exit == nil || r.exit.Code != 2 || r.accepted {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("an env key outside the allowlist is refused", func(t *testing.T) {
		for _, k := range []string{"SUDO_USER", "FROSTLINE_GATED", "LD_PRELOAD", "FROSTLINE_HOME"} {
			r := roundTrip(t, b.sock, call("tap", "", `{}`, map[string]string{k: "x"}))
			if r.exit == nil || r.exit.Code != 2 || r.exit.Error.Code != wire.CodeUsage || r.accepted {
				t.Fatalf("%s: %+v", k, r)
			}
		}
	})
	t.Run("a member's child-env path is dropped with the CLI's note", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("tap", "", `{}`, map[string]string{"FROSTLINE_CHILD_ENV_X": "/home/alice"}))
		if r.exit == nil || !strings.Contains(r.errText, "dropped: FROSTLINE_CHILD_ENV_X") {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("an internal verb is refused", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("_supervise", "", `{}`, nil))
		if r.exit == nil || r.exit.Code != 2 || !strings.Contains(r.out, "runtime's own command") {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("an unknown verb is refused", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("prewarm", "", `{}`, nil))
		if r.exit == nil || r.exit.Code != 2 || r.accepted {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("unknown args are refused", func(t *testing.T) {
		r := roundTrip(t, b.sock, call("tap", "", `{"x":1,"bogus":true}`, nil))
		if r.exit == nil || r.exit.Error.Code != wire.CodeUsage || r.accepted {
			t.Fatalf("%+v", r)
		}
	})
	raw := func(t *testing.T, payload string) reply {
		w := dial(t, b.sock)
		hdr := []byte{byte(len(payload) >> 24), byte(len(payload) >> 16), byte(len(payload) >> 8), byte(len(payload))}
		_, err := w.Unix().Write(append(hdr, payload...))
		must(t, err)
		return collect(t, w)
	}
	good, err := wire.Encode(call("tap", "", `{}`, nil))
	must(t, err)
	t.Run("a duplicate JSON key closes the connection unanswered", func(t *testing.T) {
		dup := strings.Replace(string(good), `"verb":"tap"`, `"verb":"look","verb":"tap"`, 1)
		if r := raw(t, dup); r.exit != nil || r.accepted {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("an identity field closes the connection unanswered", func(t *testing.T) {
		if r := raw(t, strings.Replace(string(good), `"cwd"`, `"user":"root","cwd"`, 1)); r.exit != nil {
			t.Fatalf("%+v", r)
		}
	})
	t.Run("an oversized frame is refused before its body", func(t *testing.T) {
		w := dial(t, b.sock)
		_, err := w.Unix().Write([]byte{0, 1, 0, 1}) // 65537 bytes announced, none sent
		must(t, err)
		if r := collect(t, w); r.exit != nil {
			t.Fatalf("%+v", r)
		}
	})
}

func TestNoNewPrivsPeerGetsTheRefusal(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^$") //nolint:gosec // the test binary itself
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_NNP_DIAL="+b.sock)
	out, err := cmd.CombinedOutput()
	var ee *exec.ExitError
	if !errors.As(err, &ee) || ee.ExitCode() != 125 {
		t.Fatalf("%v %s", err, out)
	}
}

// TestMain doubles as an NNP peer: it sets no_new_privs, calls, and exits with the service's exit code.
func TestMain(m *testing.M) {
	helperMain()
	if sock := os.Getenv("FROSTLINE_TEST_NNP_DIAL"); sock != "" {
		if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0); e != 0 {
			os.Exit(3)
		}
		c, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: sock, Net: "unix"})
		if err != nil {
			os.Exit(4)
		}
		w := wire.NewClientConn(c)
		_ = w.Send(call("tap", "", `{}`, nil))
		for {
			f, _, err := w.Recv()
			if err != nil {
				os.Exit(5)
			}
			if e, ok := f.(wire.Exit); ok {
				if e.Error == nil || e.Error.Code != wire.CodeDenied {
					os.Exit(6)
				}
				os.Exit(e.Code)
			}
		}
	}
	os.Exit(m.Run())
}

func TestPerUIDConnectionCap(t *testing.T) {
	t.Parallel()
	uid, _, _ := me(t)
	if uid == 0 {
		t.Skip("root is exempt from the per-UID connection cap")
	}
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"look": func(ctx context.Context, _ *service.Call) service.Outcome {
			select {
			case <-release:
			case <-ctx.Done():
			}
			return service.Outcome{}
		},
	})
	for i := range service.MaxPerUID {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "d"+strconv.Itoa(i), `{}`, nil)))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("connection %d was not accepted: %+v", i, frame)
		}
	}
	if got := b.srv.Slots(uid); got != service.MaxPerUID {
		t.Fatalf("service holds %d of %d slots", got, service.MaxPerUID)
	}
	r := roundTrip(t, b.sock, call("look", "dx", `{}`, nil))
	if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
		t.Fatalf("%+v", r)
	}
}

func TestDrainEndsCallsInFlight(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, 300*time.Millisecond)
	var wg sync.WaitGroup
	replies := make([]reply, 2)
	for i, verb := range []string{"tap", "look"} {
		args := `{"text":"sleep"}`
		if verb == "look" {
			args = `{}`
		}
		c := call(verb, "d"+strconv.Itoa(i), args, nil)
		if verb == "look" {
			c.Device = wire.DeviceID("sleep") // the fake CLI sleeps when "sleep" is in its argv
		}
		w := dial(t, b.sock)
		must(t, w.Send(c))
		if f, _, err := w.Recv(); err != nil || f.Type() != wire.TAccepted {
			t.Fatalf("%s not accepted: %v %v", verb, f, err) // both calls run before the stop
		}
		wg.Add(1)
		go func() { defer wg.Done(); replies[i] = collect(t, w) }()
	}
	time.Sleep(300 * time.Millisecond)
	start := time.Now()
	b.srv.Stop()
	wg.Wait()
	if took := time.Since(start); took > 4*time.Second {
		t.Fatalf("drain took %v", took)
	}
	tap, look := replies[0], replies[1]
	if tap.exit == nil || tap.exit.Error == nil || tap.exit.Error.Code != wire.CodeOutcomeUnknown || tap.exit.Error.Effect != wire.EffectUnknown {
		t.Fatalf("tap: %+v %+v", tap, tap.exit)
	}
	if look.exit == nil || look.exit.Error == nil || look.exit.Error.Code != wire.CodeServiceRestarting {
		t.Fatalf("look: %+v", look)
	}
	if b.srv.State() != service.Stopped {
		t.Fatal(b.srv.State())
	}
}

// shortSocket is a socket path under /tmp: a test TMPDIR can exceed sun_path's 107 bytes.
func shortSocket(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	return filepath.Join(dir, "s")
}

// catalog is the generated command grammar, decoded once: under the race detector one decode takes about 20 ms, and
// every box and every row of a table test asks for it. Its users only read it (a write would be a reported race).
var catalog = sync.OnceValue(func() *schema.Catalog {
	c, err := schema.Commands()
	if err != nil {
		return &schema.Catalog{}
	}
	return &c
})

// decoders: the legacy verbs', and the schema decoder of every native verb a test registers.
func decoders(handlers ...map[string]service.Handler) map[string]service.ArgsDecoder {
	d := service.SchemaDecoders(catalog())
	// look is a native verb in the catalog, so a box that runs it as a legacy verb (to exercise process draining) needs its decoder.
	d["look"] = service.SchemaDecoder(catalog(), "look")
	d["tap"] = service.SchemaDecoder(catalog(), "tap") // likewise: the fake CLI serves the legacy route of tap
	for _, native := range handlers {
		for name := range native {
			d[name] = service.SchemaDecoder(catalog(), name)
		}
	}
	return d
}

func TestPushRefusesUnauthorizedDevicesAndInvalidDestinationBeforeAccept(t *testing.T) {
	t.Parallel()
	b := newBox(t, true, time.Second)
	path := filepath.Join(t.TempDir(), "source")
	must(t, os.WriteFile(path, []byte("fixture"), 0o600))
	input, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, tc := range []struct {
		name, device, dest string
		code               wire.Code
	}{
		{"automatic", "auto", "target", wire.CodeUsage},
		{"invalid destination", "", "../target", wire.CodeUsage},
		{"owned by another member", "alice", "target", wire.CodeDenied},
		{"unavailable unowned name", "d15", "target", wire.CodeDenied},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if os.Geteuid() == 0 && tc.code == wire.CodeDenied {
				t.Skip("root bypasses member device authorization")
			}
			c := call("push-file", tc.device, fmt.Sprintf("{\"app\":\"Demo\",\"source\":\"/caller/file\",\"dest\":%q}", tc.dest), nil)
			c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}
			w := dial(t, b.sock)
			must(t, w.Send(c, input))
			r := collect(t, w)
			if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != tc.code || r.accepted {
				t.Fatalf("unauthorized call crossed admission: %+v", r)
			}
		})
	}
}

func TestPushRejectsMismatchedDescriptorBindingsBeforeAccept(t *testing.T) {
	t.Parallel()
	b := newBox(t, true, time.Second)
	path := filepath.Join(t.TempDir(), "source")
	must(t, os.WriteFile(path, []byte("fixture"), 0o600))
	input, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	source := wire.FDSpec{Name: "source", Kind: wire.FDInFile}
	app := wire.FDSpec{Name: "app", Kind: wire.FDInFile}
	for _, tc := range []struct {
		name, arguments string
		specs           []wire.FDSpec
	}{
		{"local app requires metadata", `{"app":"/caller/Foo.app","source":"/caller/source"}`, []wire.FDSpec{source}},
		{"registered app rejects metadata", `{"app":"Foo","source":"/caller/source"}`, []wire.FDSpec{source, app}},
		{"stdin requires a tar", `{"app":"Foo","source":"-"}`, []wire.FDSpec{source}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c := call("push-file", "", tc.arguments, nil)
			c.FDs = tc.specs
			files := []*os.File{input, input}[:len(tc.specs)]
			w := dial(t, b.sock)
			must(t, w.Send(c, files...))
			r := collect(t, w)
			if r.accepted || r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeUsage {
				t.Fatalf("invalid descriptor binding crossed admission: %+v", r)
			}
		})
	}
}

func TestPushStagesBothCallerDescriptorsThroughTheSocket(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	script := filepath.Join(filepath.Dir(b.state), "frostline")
	body := `#!/bin/sh
set -eu
test ! -e "$FROSTLINE_CORE_IO_DIR/source.bin"
test "$(cat "$FROSTLINE_CORE_IO_DIR/source.tar")" = archive
test "$(cat "$FROSTLINE_CORE_IO_DIR/app/Info.plist")" = plist
echo staged
`
	must(t, os.WriteFile(script, []byte(body), 0o600))
	open := func(name, text string) *os.File {
		path := filepath.Join(t.TempDir(), name)
		must(t, os.WriteFile(path, []byte(text), 0o600))
		file, err := os.Open(path) //nolint:gosec // test fixture
		must(t, err)
		t.Cleanup(func() { _ = file.Close() })
		return file
	}
	input, plist := open("archive", "archive"), open("plist", "plist")
	c := call("push-file", "", `{"app":"/caller/Foo.app","source":"-","dest":"Folder/"}`, nil)
	c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}, {Name: "app", Kind: wire.FDInFile}}
	w := dial(t, b.sock)
	must(t, w.Send(c, input, plist))
	r := collect(t, w)
	if !r.accepted || r.exit == nil || r.exit.Code != 0 || r.out != "staged\n" {
		t.Fatalf("two-slot upload did not stage both descriptors: %+v", r)
	}
}

func TestLegacyLaunchClaimAuthorizesOwner(t *testing.T) {
	t.Parallel()
	// The Python up records its claim through the core socket's _owner verb (the box runs as this test's uid, so the
	// fixture is the service account); Go's authorization then reads the same store.
	owners := testOwners(t)
	dir := t.TempDir()
	h := hostfacts.Host{State: filepath.Join(dir, "state"), GroupFile: filepath.Join(dir, "group"), PasswdFile: filepath.Join(dir, "passwd"),
		Owners: owners}
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{"_owner": ownerHandler(owners, h)})
	must(t, os.WriteFile(h.GroupFile, []byte("frostline-users:x:500:alice,bob\n"), 0o600))
	must(t, os.WriteFile(h.PasswdFile, []byte("alice:x:1001:1001::/:/bin/sh\nbob:x:1002:1002::/:/bin/sh\n"), 0o600))
	const device = "canary-core"
	// An older kit's owner.json, at the current path and the former one, never supplies an owner.
	for _, stale := range []string{filepath.Join(h.State, "devices", device), filepath.Join(h.State, "frostline-agent", "devices", device)} {
		must(t, os.MkdirAll(stale, 0o700))
		must(t, os.WriteFile(filepath.Join(stale, "owner.json"), []byte(`{"owner":"bob"}`), 0o600))
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to exercise the legacy launch reservation")
	}
	stack, err := filepath.Abs("../../../stack")
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), python, "-B", "testdata/legacy_launch.py", h.State) //nolint:gosec // python3 and the repository launch fixture
	cmd.Env = append(os.Environ(), "PYTHONPATH="+filepath.Join(stack, "tools"), "FROSTLINE_HOME="+stack, "FROSTLINE_STATE="+h.State,
		"TEST_CORE_SOCKET="+b.sock)
	if output, runErr := cmd.CombinedOutput(); runErr != nil {
		t.Fatalf("legacy launch reservation: %v\n%s", runErr, output)
	}
	for _, req := range []authz.Request{
		{Verb: "screenshot", Device: device, Read: true},
		{Verb: "tap", Device: device},
	} {
		got := authz.Decide(authz.Caller{Account: "alice", Team: true}, &req, h)
		if allowed, ok := got.(authz.Allowed); !ok || !allowed.Valid() {
			t.Errorf("%s: owner verdict = %#v", req.Verb, got)
		}
		got = authz.Decide(authz.Caller{Account: "bob", Team: true}, &req, h)
		if denied, ok := got.(authz.Denied); !ok || denied.Denial.Owner != "alice" {
			t.Errorf("%s: other member verdict = %#v", req.Verb, got)
		}
	}
}

func TestAddRejectsForeignNamespaceBeforeAccept(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root bypasses member app namespace authorization")
	}
	b := newBox(t, true, time.Second)
	path := filepath.Join(t.TempDir(), "source.tar")
	must(t, os.WriteFile(path, []byte("must not stage"), 0o600))
	input, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, args := range []string{
		`{"source":"/caller/Demo.app","shared":true}`,
		`{"source":"/caller/Demo.app","name":"foreign/Demo"}`,
	} {
		c := call("add", "", args, nil)
		c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}
		w := dial(t, b.sock)
		must(t, w.Send(c, input))
		r := collect(t, w)
		if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeUsage || r.accepted {
			t.Fatalf("member upload crossed admission: %+v", r)
		}
	}
	_, gid, account := me(t)
	group := "frostline-users:x:" + strconv.Itoa(int(gid)) + ":" + account + "\nfrostline-admin:x:4999:" + account + "\n"
	must(t, os.WriteFile(filepath.Join(filepath.Dir(b.state), "group"), []byte(group), 0o600))
	c := call("add", "", `{"source":"/caller/Demo.app","shared":true}`, nil)
	c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}
	w := dial(t, b.sock)
	must(t, w.Send(c, input))
	if r := collect(t, w); !r.accepted || r.exit == nil || r.exit.Code != 3 {
		t.Fatalf("group admin did not reach the fixture launcher: %+v", r)
	}
}

func TestCodeModeLaunchArchiveIsRefusedBeforeAccept(t *testing.T) {
	t.Parallel()
	b := newBox(t, true, time.Second)
	path := filepath.Join(t.TempDir(), "source.tar")
	must(t, os.WriteFile(path, []byte("must not stage"), 0o600))
	input, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, verb := range []string{"up", "relaunch"} {
		c := call(verb, "", `{"app":"/caller/Demo.app"}`, nil)
		c.RunOwnerOnly = true
		c.FDs = []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}}
		w := dial(t, b.sock)
		must(t, w.Send(c, input))
		r := collect(t, w)
		if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeUsage ||
			!strings.Contains(r.exit.Error.Message, "code mode launches require a registered app") || r.accepted {
			t.Fatalf("code mode launch archive crossed admission: %+v", r)
		}
	}
}
