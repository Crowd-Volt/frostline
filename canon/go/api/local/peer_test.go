package local

import (
	"context"
	"errors"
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

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/internal/devicecg"
	"frostline/internal/procfacts"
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

func me() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a uid

func admitter() *Admission { return NewAdmission(me(), "me") }

func refused(t *testing.T, a *Admission, p Peer, why string) {
	t.Helper()
	var r *Refusal
	if _, err := a.Admit(p); !errors.As(err, &r) {
		t.Fatalf("%s: admitted (%v)", why, err)
	} else if r.Message != principal.RefusedMessage {
		t.Fatalf("%s: the refused caller heard %q", why, r.Message)
	}
}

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
	got, err := admitter().Admit(p)
	if err != nil || got.UID != me() || got.Account != "me" {
		t.Fatalf("a live process of the core's account in its namespace was refused: %+v %v", got, err)
	}
}

func TestNoNewPrivsPeerIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	p, _ := peerOf(t, "nnp")
	if !p.NoNewPrivs {
		t.Fatalf("NoNewPrivs not seen: %+v", p)
	}
	refused(t, admitter(), p, "a peer that cannot gain privileges (a device's process, a sandbox)")
}

func TestExitedPeerIsRefusedPidReuse(t *testing.T) {
	p, _ := peerOf(t, "handoff")
	if p.Alive {
		t.Fatalf("an exited peer reads alive: %+v", p)
	}
	if _, err := admitter().Admit(p); err == nil {
		t.Fatal("a peer whose pid is gone was admitted")
	}
}

func TestAThreadWithNoNewPrivsIsRefused(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	p, _ := peerOf(t, "thread-nnp")
	if !p.NoNewPrivs {
		t.Fatalf("a sandboxed thread was not seen: %+v", p)
	}
	refused(t, admitter(), p, "a process with one sandboxed thread")
}

func TestAdmissionTable(t *testing.T) {
	self := me()
	live := Peer{PID: 10, UID: self, GID: self, Alive: true}
	with := func(change func(*Peer)) Peer { p := live; change(&p); return p }
	if _, err := admitter().Admit(live); err != nil {
		t.Fatalf("the account's own process was refused: %v", err)
	}
	for name, p := range map[string]Peer{
		"another account":      with(func(p *Peer) { p.UID = self + 1 }),
		"root":                 with(func(p *Peer) { p.UID = 0 }),
		"root with NoNewPrivs": with(func(p *Peer) { p.UID, p.NoNewPrivs = 0, true }),
		"NoNewPrivs":           with(func(p *Peer) { p.NoNewPrivs = true }),
		"exited":               with(func(p *Peer) { p.Alive = false }),
		"inside a device unit": with(func(p *Peer) { p.DeviceCgroup = true }),
	} {
		if self == 0 && name != "another account" {
			continue // a test run as root has no row to refuse
		}
		refused(t, admitter(), p, name)
	}
	if _, err := NewAdmission(self, "").Admit(live); err == nil {
		t.Fatal("an admission with no account name admitted a caller")
	}
}

func peerInNewMountNamespace(t *testing.T, mode string) Peer {
	t.Helper()
	if err := exec.CommandContext(t.Context(), "unshare", "-Urm", "true").Run(); err != nil {
		t.Skipf("no unprivileged user namespaces here: %v", err)
	}
	l, path := listener(t)
	cmd := exec.CommandContext(t.Context(), "unshare", "-Urm", os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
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
	p, err := ReadPeer(c)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

// The core runs inside the holder's namespace; its user's shell and front do not, and the core cannot read their namespace
// links. The mount namespace is no part of admission: a process of the account in a namespace of its own is admitted, and what
// keeps a device tree out is its NoNewPrivs and its cgroup.
func TestAPeerInAnotherMountNamespaceIsAdmittedLikeAnyOtherOfTheAccount(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	p := peerInNewMountNamespace(t, "plain")
	if int(p.UID) != os.Getuid() || !p.Alive || p.NoNewPrivs {
		t.Fatalf("%+v", p)
	}
	if _, err := admitter().Admit(p); err != nil {
		t.Fatalf("the account's process in a mount namespace of its own was refused: %v", err)
	}
	tree := p
	tree.NoNewPrivs = true // what a device tree always has
	refused(t, admitter(), tree, "a sandboxed process in a mount namespace of its own")
	tree.NoNewPrivs, tree.DeviceCgroup = false, true
	refused(t, admitter(), tree, "a process of a device unit in a mount namespace of its own")
}

// The legacy CLI the core runs is not dumpable: its /proc/PID/ns links are hidden, and its status and cgroup are not.
func TestNondumpablePeerIsAdmitted(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	p, _ := peerOf(t, "nondumpable")
	if !p.Alive || p.NoNewPrivs {
		t.Fatalf("%+v", p)
	}
	if _, err := admitter().Admit(p); err != nil {
		t.Fatal(err)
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

func TestTrustedDirRefusesDirectoriesOthersControl(t *testing.T) {
	uid := me()
	if fd, err := TrustedDir("/usr", uid); err != nil {
		t.Fatalf("/usr: %v", err)
	} else {
		_ = syscall.Close(fd)
	}
	for _, dir := range []string{t.TempDir(), "/tmp", "relative"} {
		if fd, err := TrustedDir(dir, uid); err == nil {
			_ = syscall.Close(fd)
			t.Errorf("%s was trusted", dir)
		}
	}
}

// Inside the launcher's user namespace root's folders show as the overflow uid: they are the target's ancestors there, and the
// target keeps its exact check.
func TestTrustedDirInAUserNamespaceAcceptsTheOverflowUIDForAncestorsOnly(t *testing.T) {
	if os.Getenv("FROSTLINE_TEST_USERNS_DIR") != "" {
		dir := os.Getenv("FROSTLINE_TEST_USERNS_DIR")
		uid := uint32(os.Getuid()) //nolint:gosec // a uid
		if fd, err := trustedDir(dir, uid, false); err == nil {
			_ = syscall.Close(fd)
			t.Fatalf("%s was trusted outside the launcher's namespace although its ancestors show as the overflow uid", dir)
		}
		fd, err := trustedDir(dir, uid, true)
		if err != nil {
			t.Fatalf("%s in the namespace: %v", dir, err)
		}
		_ = syscall.Close(fd)
		return
	}
	run := os.Getenv("XDG_RUNTIME_DIR")
	if run == "" || os.Getuid() == 0 {
		t.Skip("no per-user runtime directory to probe")
	}
	if err := exec.CommandContext(t.Context(), "unshare", "-Ur", "true").Run(); err != nil {
		t.Skipf("no unprivileged user namespaces here: %v", err)
	}
	cmd := exec.CommandContext(t.Context(), "unshare", "-Ur", os.Args[0], "-test.run=^TestTrustedDirInAUserNamespaceAcceptsTheOverflowUIDForAncestorsOnly$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_USERNS_DIR="+run)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
}

// The socket's own folder chain is the account's or root's and nobody else's can write it; the socket is the account's and private.
func TestTheCoreSocketMustBeTheAccountsAndPrivate(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip(err)
	}
	if fd, derr := TrustedDir(home, me()); derr != nil {
		t.Skipf("the test account's home is not a trusted chain: %v", derr)
	} else {
		_ = syscall.Close(fd)
	}
	dir, err := os.MkdirTemp(home, ".flc-")
	if err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	path := filepath.Join(dir, "c.sock")
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Skipf("no socket under home: %v", err) // a long home path
	}
	t.Cleanup(func() { _ = l.Close() })
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := CheckSocketPath(path, me()); err != nil {
		t.Fatalf("the account's private socket was refused: %v", err)
	}
	if err := os.Chmod(path, 0o660); err != nil { //nolint:gosec // the group-accessible mode the check must refuse
		t.Fatal(err)
	}
	if err := CheckSocketPath(path, me()); err == nil {
		t.Fatal("a group-accessible socket was accepted")
	}
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := CheckSocketPath(path, me()+1); err == nil {
		t.Fatal("another account's socket was accepted")
	}
}

// selfConn is a connection whose peer is this test process (SO_PEERCRED and SO_PEERPIDFD name it).
func selfConn(t *testing.T) *net.UnixConn {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	other := os.NewFile(uintptr(fds[1]), "peer")
	file := os.NewFile(uintptr(fds[0]), "conn")
	c, err := net.FileConn(file)
	_ = file.Close()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close(); _ = other.Close() })
	uc, ok := c.(*net.UnixConn)
	if !ok {
		t.Fatal("not a unix connection")
	}
	return uc
}

// TestAPeerHiddenFromProcIsReadByTheNamespaceService: hidepid=invisible hides a non-dumpable process of the core's own account
// (a core step, a supervisor) from the core, so the admission asks the namespace service, naming the peer by its pidfs inode,
// and admits only what the service read for exactly those credentials (#2134 B').
func TestAPeerHiddenFromProcIsReadByTheNamespaceService(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	procRoot = t.TempDir() // nothing of the peer is visible
	t.Cleanup(func() { procRoot = "/proc" })
	pidfd, err := unix.PidfdOpen(os.Getpid(), 0)
	if err != nil {
		t.Fatal(err)
	}
	var st syscall.Stat_t
	if err = syscall.Fstat(pidfd, &st); err != nil {
		t.Fatal(err)
	}
	_ = syscall.Close(pidfd)
	uid, gid := me(), uint32(os.Getgid()) //nolint:gosec // a gid
	mine := procfacts.Facts{Cgroup: "/user.slice/user-1000.slice/session-1.scope", UIDs: [4]uint32{uid, uid, uid, uid},
		GIDs: [4]uint32{gid, gid, gid, gid}}
	ask := func(f procfacts.Facts, fail error) (Peer, []uint64, error) {
		var asked []uint64
		p, rerr := readPeer(selfConn(t), func(pid int32, ino uint64) (procfacts.Facts, error) {
			if int(pid) != os.Getpid() {
				t.Errorf("asked about pid %d", pid)
			}
			asked = append(asked, ino)
			return f, fail
		})
		return p, asked, rerr
	}
	p, asked, err := ask(mine, nil)
	if err != nil || !p.Alive || p.NoNewPrivs || p.DeviceCgroup || p.Cgroup != "0::"+mine.Cgroup+"\n" {
		t.Fatalf("%+v %v", p, err)
	}
	if len(asked) != 1 || asked[0] != st.Ino {
		t.Fatalf("asked %v, want the pidfs inode %d", asked, st.Ino)
	}
	if _, err = admitter().Admit(p); err != nil {
		t.Fatal(err)
	}
	if _, err = readPeer(selfConn(t), nil); err == nil {
		t.Fatal("a hidden peer was admitted with no namespace service")
	}
	other := mine
	other.UIDs[2] = uid + 1
	if _, _, err = ask(other, nil); err == nil {
		t.Fatal("facts with another saved uid were taken")
	}
	if _, _, err = ask(mine, errors.New("no such process of yours")); err == nil {
		t.Fatal("a refusal of the service was taken")
	}
	nnp := mine
	nnp.NoNewPrivs = true
	p, _, err = ask(nnp, nil)
	if err != nil || !p.NoNewPrivs {
		t.Fatalf("%+v %v", p, err)
	}
	refused(t, admitter(), p, "NoNewPrivs")
	for _, unit := range []string{devicecg.Prefix, devicecg.KeeperPrefix} { // a device, and what dials for one
		device := mine
		device.Cgroup = "/user.slice/user-1000.slice/user@1000.service/app.slice/" + unit + "x.service"
		if p, _, err = ask(device, nil); err != nil || !p.DeviceCgroup {
			t.Fatalf("%+v %v", p, err)
		}
		refused(t, admitter(), p, unit)
	}
}

// TestAHiddenSenderIsReadByTheNamespaceService: a call's sender /proc hides is admitted on the service's facts, and only on them.
func TestAHiddenSenderIsReadByTheNamespaceService(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: the table has no row for root")
	}
	procRoot = t.TempDir()
	t.Cleanup(func() { procRoot = "/proc" })
	pidfd, err := unix.PidfdOpen(os.Getpid(), 0)
	if err != nil {
		t.Fatal(err)
	}
	file := os.NewFile(uintptr(pidfd), "pidfd")
	t.Cleanup(func() { _ = file.Close() })
	uid, gid := me(), uint32(os.Getgid())                                            //nolint:gosec // a gid
	sender := &wire.Sender{Pidfd: file, PID: int32(os.Getpid()), UID: uid, GID: gid} //nolint:gosec // a pid
	mine := procfacts.Facts{Cgroup: "/user.slice/x.scope", UIDs: [4]uint32{uid, uid, uid, uid}, GIDs: [4]uint32{gid, gid, gid, gid}}
	asked := 0
	says := func(f procfacts.Facts) Hidden {
		return func(int32, uint64) (procfacts.Facts, error) { asked++; return f, nil }
	}
	p, err := InspectSender(sender, says(mine))
	if err != nil || !p.Alive || p.NoNewPrivs || p.DeviceCgroup || p.Cgroup != "0::/user.slice/x.scope\n" {
		t.Fatalf("%+v %v", p, err)
	}
	if asked != 1 { // each costs the caller two milliseconds and more, and one answer holds all that is checked
		t.Fatalf("the service was asked %d times about one sender", asked)
	}
	sealed := mine
	sealed.NoNewPrivs = true
	if p, err = InspectSender(sender, says(sealed)); err != nil || !p.NoNewPrivs {
		t.Fatalf("a hidden sender that set NoNewPrivs: %+v %v", p, err)
	}
	if _, err = InspectSender(sender, nil); err == nil {
		t.Fatal("a hidden sender was admitted with no namespace service")
	}
	changed := mine
	changed.GIDs[1] = gid + 1
	if _, err = InspectSender(sender, says(changed)); err == nil {
		t.Fatal("a hidden sender whose effective gid changed was admitted")
	}
	gone := exec.CommandContext(t.Context(), "true")
	if err = gone.Start(); err != nil {
		t.Fatal(err)
	}
	ended, err := unix.PidfdOpen(gone.Process.Pid, 0)
	if err != nil {
		t.Fatal(err)
	}
	other := os.NewFile(uintptr(ended), "pidfd")
	defer func() { _ = other.Close() }()
	during := func(int32, uint64) (procfacts.Facts, error) { _ = gone.Wait(); return mine, nil } // it ends while the service reads it
	p, err = InspectSender(&wire.Sender{Pidfd: other, PID: sender.PID, UID: uid, GID: gid}, during)
	if err == nil && p.Alive {
		t.Fatal("a hidden sender that ended during the reads is said to live")
	}
}

// SEC-2603 N2: the agent-device front's InspectProcess has no facts link, so a holder /proc does not show (hidepid=invisible hides
// a non-dumpable process of the account) is refused, in a process's words, not a call sender's; a visible one is read.
func TestTheFrontRefusesAHolderProcHides(t *testing.T) {
	holds := func() bool { return true }
	p, err := InspectProcess(int32(os.Getpid()), holds) //nolint:gosec // a pid
	if err != nil || int(p.PID) != os.Getpid() || p.UID != me() {
		t.Fatalf("a visible holder: %+v, %v", p, err)
	}
	procRoot = t.TempDir() // nothing of the holder is visible, as under hidepid=invisible
	t.Cleanup(func() { procRoot = "/proc" })
	_, err = InspectProcess(int32(os.Getpid()), holds) //nolint:gosec // a pid
	if err == nil || !errors.Is(err, os.ErrNotExist) || !strings.HasPrefix(err.Error(), "process status: ") {
		t.Fatalf("a holder /proc hides: %v, want a refusal in a process's words", err)
	}
}
