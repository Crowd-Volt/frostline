package local

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/domain/principal"
)

// The test binary doubles as a peer process: FROSTLINE_TEST_PEER=nnp|plain|handoff connects to FROSTLINE_TEST_SOCK.
func TestMain(m *testing.M) {
	switch os.Getenv("FROSTLINE_TEST_PEER") {
	case "":
		os.Exit(m.Run())
	case "nnp":
		if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 38 /* PR_SET_NO_NEW_PRIVS */, 1, 0, 0, 0, 0); e != 0 {
			os.Exit(3)
		}
		hold()
	case "plain":
		hold()
	case "nondumpable":
		if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 4 /* PR_SET_DUMPABLE */, 0, 0, 0, 0, 0); e != 0 {
			os.Exit(3)
		}
		hold()
	case "thread-nnp":
		// One sandboxed thread in an otherwise native process: the flag is per thread.
		done := make(chan struct{})
		go func() {
			runtime.LockOSThread() // never unlocked: the thread dies with the goroutine's end
			if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0); e != 0 {
				os.Exit(3)
			}
			close(done)
			select {}
		}()
		<-done
		hold()
	case "handoff":
		// Connect, hand the connected socket to a long-lived child, and exit: the authenticated pid is gone while the
		// connection lives on, which is how a reused pid would look.
		c, err := (&net.Dialer{}).DialContext(context.Background(), "unix", os.Getenv("FROSTLINE_TEST_SOCK"))
		if err != nil {
			os.Exit(4)
		}
		u, ok := c.(*net.UnixConn)
		if !ok {
			os.Exit(4)
		}
		f, _ := u.File()
		cmd := exec.CommandContext(context.Background(), "sleep", "5")
		cmd.ExtraFiles = []*os.File{f}
		if cmd.Start() != nil {
			os.Exit(5)
		}
		os.Exit(0)
	}
}

func hold() {
	c, err := (&net.Dialer{}).DialContext(context.Background(), "unix", os.Getenv("FROSTLINE_TEST_SOCK"))
	if err != nil {
		os.Exit(4)
	}
	buf := make([]byte, 1)
	_, _ = c.Read(buf) // hold the connection until the test ends it
	os.Exit(0)
}

func listener(t *testing.T) (*net.UnixListener, string) {
	path := shortSocket(t)
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	if err := PassSenders(l); err != nil {
		t.Fatal(err)
	}
	return l, path
}

func peerOf(t *testing.T, mode string) (Peer, *exec.Cmd) {
	l, path := listener(t)
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^$") //nolint:gosec // the test binary itself
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_PEER="+mode, "FROSTLINE_TEST_SOCK="+path)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	if err := l.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	c, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	if mode == "handoff" {
		_ = cmd.Wait() // the connecting process has exited (and is reaped); its socket lives on in `sleep`
	}
	p, err := ReadPeer(c)
	if err != nil && mode != "handoff" {
		t.Fatal(err)
	}
	return p, cmd
}

func u32(v uint32) *uint32 { return &v }

// fakeAccounts names every uid acctUID and puts it in the groups listed for it.
type fakeAccounts map[uint32][]uint32

func (fakeAccounts) Name(uid uint32) (string, error) { return "acct" + strconv.Itoa(int(uid)), nil }
func (fakeAccounts) UID(name string) (uint32, error) {
	n, err := strconv.ParseUint(strings.TrimPrefix(name, "acct"), 10, 32)
	return uint32(n), err
}
func (f fakeAccounts) GroupIDs(uid uint32) ([]uint32, error) {
	return append([]uint32{uid}, f[uid]...), nil
}

var names = fakeAccounts{1001: {500}, 1002: {500}}

func TestPeerCredentialsOfALiveNativeProcess(t *testing.T) {
	p, cmd := peerOf(t, "plain")
	if int(p.PID) != cmd.Process.Pid || int(p.UID) != os.Getuid() || int(p.GID) != os.Getgid() {
		t.Fatalf("%+v", p)
	}
	if want, err := os.ReadFile("/proc/" + strconv.Itoa(cmd.Process.Pid) + "/cgroup"); err != nil || p.Cgroup != string(want) || p.Cgroup == "" {
		t.Fatalf("the peer's cgroup was %q, want %q (%v)", p.Cgroup, want, err)
	}
	if p.NoNewPrivs || !p.Alive {
		t.Fatalf("%+v", p)
	}
	groups, _ := os.Getgroups()
	if len(p.Groups) != len(groups) {
		t.Fatalf("groups %v, want %v", p.Groups, groups)
	}
}

func TestServiceUIDWithNoNewPrivsIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: fixture needs a non-root peer to exercise the service UID policy")
	}
	p, _ := peerOf(t, "nnp")
	if !p.NoNewPrivs {
		t.Fatalf("NoNewPrivs not seen: %+v", p)
	}
	pol := Policy{SvcUID: p.UID}
	var r *Refusal
	if _, err := pol.Admit(p, names); !errors.As(err, &r) {
		t.Fatalf("a guest-like service-uid peer was admitted: %v", err)
	}
	if r.Message != principal.RefusedMessage {
		t.Fatal(r.Message)
	}
	// The same uid, as a member or the admin, is refused too: NoNewPrivs is refused for every uid but root.
	for _, pol := range []Policy{{SvcUID: 1, AdminUID: u32(p.UID)}, {SvcUID: 1, UsersGID: u32(p.GID)}} {
		if _, err := pol.Admit(p, names); !errors.As(err, &r) {
			t.Fatalf("NoNewPrivs peer admitted by %+v", pol)
		}
	}
}

func TestExitedPeerIsRefusedPidReuse(t *testing.T) {
	p, _ := peerOf(t, "handoff")
	if p.Alive {
		t.Fatalf("an exited peer reads alive: %+v", p)
	}
	pol := Policy{SvcUID: uint32(os.Getuid())} //nolint:gosec // a uid
	if _, err := pol.Admit(p, names); err == nil {
		t.Fatal("a peer whose pid is gone was admitted")
	}
}

func TestAdmissionTable(t *testing.T) {
	live := func(uid, gid uint32, groups ...uint32) Peer {
		return Peer{PID: 10, UID: uid, GID: gid, Groups: groups, Alive: true, SameMountNS: true}
	}
	pol := Policy{SvcUID: 999, AdminUID: u32(1000), UsersGID: u32(500)}
	cases := []struct {
		pol  Policy
		name string
		role principal.Role
		peer Peer
	}{
		{name: "root", pol: pol, peer: live(0, 0), role: principal.RoleRoot},
		{name: "root with NoNewPrivs", pol: pol, peer: Peer{PID: 10, Alive: true, NoNewPrivs: true}, role: principal.RoleRoot},
		{name: "service user", pol: pol, peer: live(999, 999), role: principal.RoleService},
		{name: "service user NNP", pol: pol, peer: Peer{PID: 10, UID: 999, Alive: true, NoNewPrivs: true, SameMountNS: true}, role: ""},
		{name: "service user in a device unit", pol: pol, peer: Peer{PID: 10, UID: 999, Alive: true, SameMountNS: true, DeviceCgroup: true}, role: ""},
		{name: "service user in another mount namespace", pol: pol, peer: Peer{PID: 10, UID: 999, Alive: true}, role: ""},
		{name: "member removed from the group since login", pol: pol, peer: live(1003, 1003, 500), role: ""},
		{name: "member in a device unit is still a member", pol: pol, peer: Peer{PID: 10, UID: 1001, GID: 1001, Groups: []uint32{500}, Alive: true, DeviceCgroup: true}, role: principal.RoleMember},
		{name: "service user exited", pol: pol, peer: Peer{PID: 10, UID: 999}, role: ""},
		{name: "admin", pol: pol, peer: live(1000, 1000), role: principal.RoleAdmin},
		{name: "admin on a single-user box", pol: Policy{SvcUID: 999, AdminUID: u32(1000)}, peer: live(1000, 1000), role: principal.RoleAdmin},
		{name: "member by supplementary group", pol: pol, peer: live(1001, 1001, 27, 500), role: principal.RoleMember},
		{name: "member by primary group", pol: pol, peer: live(1002, 500), role: principal.RoleMember},
		{name: "member by live database only (no login vector)", pol: pol, peer: live(1002, 1002), role: ""},
		{name: "member NNP", pol: pol, peer: Peer{PID: 10, UID: 1001, Groups: []uint32{500}, Alive: true, NoNewPrivs: true}, role: ""},
		{name: "stranger", pol: pol, peer: live(1004, 1004, 27), role: ""},
		{name: "group member on a single-user box", pol: Policy{SvcUID: 999, AdminUID: u32(1000)}, peer: live(1001, 500, 500), role: ""},
		{name: "nobody on a box with no admin", pol: Policy{SvcUID: 999}, peer: live(1000, 1000), role: ""},
	}
	for _, c := range cases {
		got, err := c.pol.Admit(c.peer, names)
		if c.role == "" {
			var r *Refusal
			if !errors.As(err, &r) {
				t.Errorf("%s: admitted as %s", c.name, got.Role)
			}
			continue
		}
		if err != nil || got.Role != c.role || got.UID != c.peer.UID || got.Account != "acct"+strconv.Itoa(int(c.peer.UID)) {
			t.Errorf("%s: %+v %v", c.name, got, err)
		}
	}
	if _, err := pol.Admit(live(1000, 1000), noAccounts{}); err == nil {
		t.Fatal("a uid without an account name was admitted")
	}
}

func TestParsePolicy(t *testing.T) {
	good := []string{
		`{"admin_uid":1000,"users_gid":null,"svc_uid":999}`,
		`{"admin_uid":null,"users_gid":500,"svc_uid":999}`,
	}
	for _, g := range good {
		if _, err := ParsePolicy([]byte(g)); err != nil {
			t.Fatalf("%s: %v", g, err)
		}
	}
	bad := []string{
		`{"admin_uid":1000,"users_gid":null}`,
		`{"admin_uid":1000,"users_gid":null,"svc_uid":999,"extra":1}`,
		`{"admin_uid":1000,"admin_uid":1001,"users_gid":null,"svc_uid":999}`,
		`{"admin_uid":0,"users_gid":null,"svc_uid":999}`,
		`{"admin_uid":999,"users_gid":null,"svc_uid":999}`,
		`{"admin_uid":null,"users_gid":null,"svc_uid":0}`,
		`{"admin_uid":null,"users_gid":null,"svc_uid":null}`,
		`{"admin_uid":-1,"users_gid":null,"svc_uid":999}`,
		`{"admin_uid":"1000","users_gid":null,"svc_uid":999}`,
	}
	for _, b := range bad {
		if _, err := ParsePolicy([]byte(b)); err == nil {
			t.Fatalf("accepted %s", b)
		}
	}
}

func TestLoadPolicyRefusesAFileRootDoesNotOwn(t *testing.T) {
	path := filepath.Join(t.TempDir(), "callers.json")
	if err := os.WriteFile(path, []byte(`{"admin_uid":null,"users_gid":null,"svc_uid":999}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if os.Getuid() != 0 {
		if _, err := LoadPolicy(path); err == nil {
			t.Fatal("a callers.json owned by a non-root user was accepted")
		}
	}
	link := filepath.Join(t.TempDir(), "link.json")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadPolicy(link); err == nil {
		t.Fatal("a symlinked callers.json was accepted")
	}
}

type noAccounts struct{}

func (noAccounts) Name(uint32) (string, error)       { return "", errors.New("no such user") }
func (noAccounts) UID(string) (uint32, error)        { return 0, errors.New("no such user") }
func (noAccounts) GroupIDs(uint32) ([]uint32, error) { return nil, errors.New("no such user") }

func TestAThreadWithNoNewPrivsIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: fixture needs a non-root peer to exercise the service UID policy")
	}
	p, _ := peerOf(t, "thread-nnp")
	if !p.NoNewPrivs {
		t.Fatalf("a sandboxed thread was not seen: %+v", p)
	}
	if _, err := (Policy{SvcUID: p.UID}).Admit(p, names); err == nil {
		t.Fatal("admitted")
	}
}

func TestServiceUIDInAnotherMountNamespaceIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: fixture needs a non-root peer to exercise the service UID policy")
	}
	if err := exec.CommandContext(t.Context(), "unshare", "-Urm", "true").Run(); err != nil {
		t.Skipf("no unprivileged user namespaces here: %v", err)
	}
	l, path := listener(t)
	cmd := exec.CommandContext(t.Context(), "unshare", "-Urm", os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_PEER=plain", "FROSTLINE_TEST_SOCK="+path)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	if err := l.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	c, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	p, err := ReadPeer(c)
	if err != nil {
		t.Fatal(err)
	}
	if int(p.UID) != os.Getuid() || p.SameMountNS || !p.Alive || p.NoNewPrivs {
		t.Fatalf("%+v", p)
	}
	if _, err := (Policy{SvcUID: p.UID}).Admit(p, names); err == nil {
		t.Fatal("a service-uid process in another mount namespace was admitted")
	}
}

// The legacy CLI the core runs is not dumpable, so its /proc/PID/ns/mnt is hidden from the core: a service-uid peer of
// the core's own namespace is still recognised (by its mount table) and admitted as the service.
func TestNondumpableServicePeerInTheCoresNamespaceIsAdmitted(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: fixture needs a non-root peer to exercise the service UID policy")
	}
	p, _ := peerOf(t, "nondumpable")
	if _, err := os.Readlink(fmt.Sprintf("/proc/%d/ns/mnt", p.PID)); err == nil {
		t.Skip("this kernel lets the test read a non-dumpable peer's namespace link: nothing to cover")
	}
	if !p.SameMountNS || !p.Alive {
		t.Fatalf("%+v", p)
	}
	got, err := (Policy{SvcUID: p.UID}).Admit(p, names)
	if err != nil || got.Role != principal.RoleService {
		t.Fatalf("%+v %v", got, err)
	}
}

// ... and the mount table is no way round the namespace check: a non-dumpable peer in another mount namespace has other
// mount ids and is refused.
func TestNondumpableServicePeerInAnotherMountNamespaceIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: fixture needs a non-root peer to exercise the service UID policy")
	}
	if err := exec.CommandContext(t.Context(), "unshare", "-Urm", "true").Run(); err != nil {
		t.Skipf("no unprivileged user namespaces here: %v", err)
	}
	l, path := listener(t)
	cmd := exec.CommandContext(t.Context(), "unshare", "-Urm", os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_PEER=nondumpable", "FROSTLINE_TEST_SOCK="+path)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	if err := l.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	c, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	p, err := ReadPeer(c)
	if err != nil {
		t.Fatal(err)
	}
	if p.SameMountNS {
		t.Fatalf("a non-dumpable peer in another mount namespace was taken for the core's: %+v", p)
	}
	if _, err := (Policy{SvcUID: p.UID}).Admit(p, names); err == nil {
		t.Fatal("a non-dumpable service-uid process in another mount namespace was admitted")
	}
}

func TestDeviceCgroupPath(t *testing.T) {
	yes := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-h85-I-x.service\n",
		"0::/system.slice/ios-linux-app-x.service/runner\n",
		"12:pids:/user.slice/ios-linux-app-a.service\n0::/user.slice\n",
	}
	no := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/frostline-gc.service\n",
		"0::/system.slice/frostline-core.service\n",
		"0::/user.slice/x-ios-linux-app-y.service\n",
		"",
	}
	for _, s := range yes {
		if !DeviceCgroupPath(s) {
			t.Errorf("not seen as a device unit: %q", s)
		}
	}
	for _, s := range no {
		if DeviceCgroupPath(s) {
			t.Errorf("seen as a device unit: %q", s)
		}
	}
}

func TestOwnProcessIsInOwnMountNamespace(t *testing.T) {
	same, err := sameMountNS("/proc/self", true)
	if err != nil || !same {
		t.Fatal(same, err)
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

func TestAReplacedPolicyFileTakesEffectAtTheNextAdmission(t *testing.T) {
	path := filepath.Join(t.TempDir(), "callers.json")
	write := func(body string) {
		tmp := path + ".new"
		if err := os.WriteFile(tmp, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(tmp, path); err != nil { // install.sh replaces it atomically
			t.Fatal(err)
		}
	}
	write(`{"admin_uid":1000,"users_gid":null,"svc_uid":999}`)
	f := newTestPolicyFile(path)
	admin := Peer{PID: 10, UID: 1000, GID: 1000, Alive: true, SameMountNS: true}
	pol, err := f.Current()
	if err != nil {
		t.Fatal(err)
	}
	if _, aerr := pol.Admit(admin, names); aerr != nil {
		t.Fatal("the admin was refused", aerr)
	}
	write(`{"admin_uid":null,"users_gid":null,"svc_uid":999}`) // the admin rule is removed
	pol, err = f.Current()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := pol.Admit(admin, names); err == nil {
		t.Fatal("the former admin was admitted after the policy changed")
	}
	write(`{"admin_uid":`) // a broken file refuses everyone
	if _, err := f.Current(); err == nil {
		t.Fatal("a broken policy file was accepted")
	}
}

func TestAnAccountTheCLICannotRepresentIsRefused(t *testing.T) {
	pol := Policy{SvcUID: 999, AdminUID: u32(1000)}
	odd := oddAccounts{}
	if _, err := pol.Admit(Peer{PID: 10, UID: 1000, GID: 1000, Alive: true}, odd); err == nil {
		t.Fatal("an account named outside OWNER_RE was admitted")
	}
}

type oddAccounts struct{}

func (oddAccounts) Name(uint32) (string, error)           { return "bad name", nil }
func (oddAccounts) UID(string) (uint32, error)            { return 0, errors.New("no such user") }
func (oddAccounts) GroupIDs(uid uint32) ([]uint32, error) { return []uint32{uid}, nil }

func TestTrustedDirRefusesDirectoriesOthersControl(t *testing.T) {
	if fd, err := TrustedDir("/usr"); err != nil {
		t.Fatalf("/usr: %v", err)
	} else {
		_ = syscall.Close(fd)
	}
	for _, dir := range []string{t.TempDir(), "/tmp", "relative"} {
		if fd, err := TrustedDir(dir); err == nil {
			_ = syscall.Close(fd)
			t.Errorf("%s was trusted", dir)
		}
	}
}

func TestAFifoInPlaceOfThePolicyIsRefusedNotWaitedOn(t *testing.T) {
	path := filepath.Join(t.TempDir(), "callers.json")
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { _, err := newTestPolicyFile(path).Current(); done <- err }()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("a FIFO was read as the policy")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the policy read waited on a FIFO")
	}
}
