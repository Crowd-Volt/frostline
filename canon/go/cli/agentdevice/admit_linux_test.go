//go:build linux

package agentdevice

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/api/local"
	"frostline/cli/rn"
	"frostline/internal/devicecg"
)

// connectEnv makes this test binary a client: it connects to the address, waits for the adapter to close, and exits.
const connectEnv = "FROSTLINE_AGENTDEVICE_TEST_CONNECT"

// compatEnv makes this test binary the adapter over the fake core, running the rest of its arguments as the client: the
// host-only compat check (valtools/agentdevice) runs the published agent-device clients against it in a sandbox. The
// sandbox's namespaces hide the host's cgroup tree, so admission there is the secret's; the tests above cover the kernel's.
const compatEnv = "FROSTLINE_AGENTDEVICE_COMPAT"

func TestMain(m *testing.M) {
	if ReaperAsked(os.Getenv) { // a launch's watcher, started again from this test binary
		os.Exit(Reap())
	}
	if os.Getenv(compatEnv) == "1" && len(os.Args) > 1 {
		env := make([]string, 0)
		for _, kv := range os.Environ() {
			if !strings.HasPrefix(kv, compatEnv+"=") {
				env = append(env, kv)
			}
		}
		os.Exit(Run(context.Background(), &Options{Core: &fakeCore{}, Admit: func(net.Conn, string) error { return nil }, Stderr: os.Stderr,
			Device: "d1", Version: "compat", Env: env, Command: os.Args[1:]}))
	}
	if mode := os.Getenv(checkEnv); mode != "" && len(os.Args) > 1 {
		os.Exit(checkMain(mode, os.Args[1]))
	}
	if mode := os.Getenv(childEnv); mode != "" {
		os.Exit(childMain(mode))
	}
	if mode := os.Getenv(heldChildEnv); mode != "" {
		os.Exit(heldChild(mode))
	}
	if mode := os.Getenv(heldEnv); mode != "" {
		os.Exit(heldClient(mode, os.Getenv(connectEnv)))
	}
	if addr := os.Getenv(connectEnv); addr != "" {
		conn, err := (&net.Dialer{}).DialContext(context.Background(), "tcp4", addr)
		if err != nil {
			os.Exit(3)
		}
		_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
		_, _ = io.Copy(io.Discard, conn)
		os.Exit(0)
	}
	os.Exit(m.Run())
}

// heldEnv makes this test binary a client whose socket a child holds too: the child (heldChildEnv) makes itself
// non-dumpable, so its /proc/PID/fd cannot be read, and with "nnp" sets NoNewPrivs; the parent connects only then.
const (
	heldEnv      = "FROSTLINE_AGENTDEVICE_TEST_HELD"
	heldChildEnv = "FROSTLINE_AGENTDEVICE_TEST_HELD_CHILD"
)

func heldClient(mode, addr string) int {
	ap, err := netip.ParseAddrPort(addr)
	if err != nil {
		return 3
	}
	fd, err := unix.Socket(unix.AF_INET, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		return 3
	}
	sock := os.NewFile(uintptr(fd), "socket")
	child := exec.CommandContext(context.Background(), os.Args[0]) // #nosec G204 -- this test binary
	for _, kv := range os.Environ() {
		if !strings.HasPrefix(kv, heldEnv+"=") && !strings.HasPrefix(kv, connectEnv+"=") {
			child.Env = append(child.Env, kv)
		}
	}
	child.Env = append(child.Env, heldChildEnv+"="+mode)
	child.ExtraFiles = []*os.File{sock}
	stdin, err1 := child.StdinPipe()
	stdout, err2 := child.StdoutPipe()
	if err1 != nil || err2 != nil || child.Start() != nil {
		return 3
	}
	defer func() { _ = stdin.Close(); _ = child.Wait() }()
	if line, rerr := bufio.NewReader(stdout).ReadString('\n'); rerr != nil || line != "ready\n" {
		return 4
	}
	if cerr := unix.Connect(fd, &unix.SockaddrInet4{Port: int(ap.Port()), Addr: ap.Addr().As4()}); cerr != nil {
		return 5
	}
	conn, err := net.FileConn(sock)
	if err != nil {
		return 5
	}
	_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
	_, _ = io.Copy(io.Discard, conn)
	return 0
}

// heldChild holds the inherited socket (fd 3) until its stdin closes.
func heldChild(mode string) int {
	runtime.LockOSThread()
	if mode == "nnp" {
		if err := unix.Prctl(unix.PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0); err != nil {
			return 3
		}
	}
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return 3
	}
	if _, err := os.Stdout.WriteString("ready\n"); err != nil {
		return 3
	}
	_, _ = io.Copy(io.Discard, os.Stdin)
	return 0
}

const ourUID = 1000

func fakeKernel() *kernelAdmission {
	cg := uint64(77)
	return &kernelAdmission{
		peerSocket: func(net.Conn) (rn.PeerSock, bool) { return rn.PeerSock{UID: ourUID, Inode: 5, CgroupID: &cg}, true },
		holders:    func(uint32, uint32) ([]int32, error) { return []int32{42}, nil },
		inspect: func(pid int32, holds func() bool) (local.Peer, error) {
			return local.Peer{PID: pid, UID: ourUID, GID: ourUID, Alive: true, Cgroup: "0::/user.slice/app.scope\n"}, nil
		},
		holds:     func(int32, uint32) bool { return true },
		cgroupID:  func(string) (uint64, bool) { return 77, true },
		cmdline:   func(int32) ([]byte, error) { return []byte("agent-device\x00snapshot\x00"), nil },
		admission: local.NewAdmission(ourUID, "member"),
		uid:       ourUID,
	}
}

// Each case reverts one check of the admission: the fake kernel answers like a good peer except in that one respect.
func TestKernelAdmissionRefusesEachBadPeer(t *testing.T) {
	if err := fakeKernel().admit(nil, testSecret); err != nil {
		t.Fatalf("a good peer was refused: %v", err)
	}
	cases := map[string]func(k *kernelAdmission){
		"sock_diag does not answer": func(k *kernelAdmission) {
			k.peerSocket = func(net.Conn) (rn.PeerSock, bool) { return rn.PeerSock{}, false }
		},
		"another uid": func(k *kernelAdmission) {
			cg := uint64(77)
			k.peerSocket = func(net.Conn) (rn.PeerSock, bool) { return rn.PeerSock{UID: 0, Inode: 5, CgroupID: &cg}, true }
		},
		"no cgroup id": func(k *kernelAdmission) {
			k.peerSocket = func(net.Conn) (rn.PeerSock, bool) { return rn.PeerSock{UID: ourUID, Inode: 5}, true }
		},
		"no holder": func(k *kernelAdmission) { k.holders = func(uint32, uint32) ([]int32, error) { return nil, nil } },
		"holder unreadable": func(k *kernelAdmission) {
			k.inspect = func(int32, func() bool) (local.Peer, error) { return local.Peer{}, errors.New("gone") }
		},
		"device cgroup holder": func(k *kernelAdmission) {
			k.inspect = func(pid int32, _ func() bool) (local.Peer, error) {
				return local.Peer{PID: pid, UID: ourUID, Alive: true, DeviceCgroup: true, Cgroup: "0::/user.slice/ios-linux-app-x.scope\n"}, nil
			}
		},
		"NoNewPrivs holder": func(k *kernelAdmission) {
			k.inspect = func(pid int32, _ func() bool) (local.Peer, error) {
				return local.Peer{PID: pid, UID: ourUID, Alive: true, NoNewPrivs: true, Cgroup: "0::/user.slice/app.scope\n"}, nil
			}
		},
		"holder exited": func(k *kernelAdmission) {
			k.inspect = func(pid int32, _ func() bool) (local.Peer, error) {
				return local.Peer{PID: pid, UID: ourUID, Cgroup: "0::/user.slice/app.scope\n"}, nil
			}
		},
		"socket made in another cgroup": func(k *kernelAdmission) { k.cgroupID = func(string) (uint64, bool) { return 78, true } },
	}
	for name, breakIt := range cases {
		t.Run(name, func(t *testing.T) {
			k := fakeKernel()
			breakIt(k)
			if err := k.admit(nil, testSecret); err == nil {
				t.Fatal("admitted")
			} else if strings.Contains(err.Error(), testSecret) {
				t.Fatalf("the refusal carries the secret: %v", err)
			}
		})
	}
	k := fakeKernel()
	k.cmdline = func(int32) ([]byte, error) {
		return []byte("agent-device\x00--daemon-auth-token\x00" + testSecret + "\x00"), nil
	}
	if err := k.admit(nil, testSecret); !errors.Is(err, ErrSecretLeaked) {
		t.Fatalf("a command line with the secret: %v", err)
	}
}

// realRig listens with the real kernel admission and records refusals.
type realRig struct {
	listener net.Listener
	admitted chan net.Conn
	refused  []error
	mu       sync.Mutex
}

func newRealRig(t *testing.T) *realRig {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	r := &realRig{listener: listener, admitted: make(chan net.Conn, 4)}
	al := newAdmitListener(listener, KernelAdmission(), testSecret,
		func(err error) { r.mu.Lock(); r.refused = append(r.refused, err); r.mu.Unlock() })
	go func() {
		for {
			c, err := al.Accept()
			if err != nil {
				return
			}
			go func() { // as the HTTP server's first read does: admission in the connection's own goroutine
				if ac, ok := c.(*admittedConn); !ok || ac.admitted() != nil {
					_ = c.Close()
					return
				}
				r.admitted <- c
			}()
		}
	}()
	t.Cleanup(func() { _ = listener.Close() })
	return r
}

func (r *realRig) refusals() []error {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]error(nil), r.refused...)
}

// runClient runs this test binary as a client under prefix (setpriv, systemd-run) and waits for it.
func (r *realRig) runClient(t *testing.T, prefix ...string) error {
	t.Helper()
	argv := append(append([]string{}, prefix...), os.Args[0])
	cmd := exec.CommandContext(t.Context(), argv[0], argv[1:]...) // #nosec G204 -- the test binary under a fixed wrapper
	cmd.Env = append(os.Environ(), connectEnv+"="+r.listener.Addr().String())
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Logf("%v: %s", argv, out)
	}
	return err
}

func TestKernelAdmissionRealPeers(t *testing.T) {
	r := newRealRig(t)
	conn, err := (&net.Dialer{}).DialContext(t.Context(), "tcp4", r.listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	select {
	case c := <-r.admitted:
		_ = c.Close()
	case <-time.After(5 * time.Second):
		if _, ok := rn.PeerSocket(conn, 0); !ok {
			t.Skipf("this kernel has no sock_diag for loopback TCP: %v", r.refusals())
		}
		t.Fatalf("this process was refused: %v", r.refusals())
	}

	t.Run("NoNewPrivs", func(t *testing.T) {
		setpriv, err := exec.LookPath("setpriv")
		if err != nil {
			t.Skip("no setpriv")
		}
		before := len(r.refusals())
		if err := r.runClient(t, setpriv, "--no-new-privs"); err != nil {
			t.Fatal(err)
		}
		got := r.refusals()
		if len(got) != before+1 || !strings.Contains(got[before].Error(), "NoNewPrivs") {
			t.Fatalf("a NoNewPrivs peer: %v", got)
		}
		select {
		case <-r.admitted:
			t.Fatal("the NoNewPrivs peer was admitted")
		default:
		}
	})

	// The child is non-dumpable, so the account cannot read its /proc/PID/fd (with hidepid it is not even listed), and has
	// NoNewPrivs. Admission does not see it: the readable parent made the socket in its own cgroup and passes, so the
	// connection is admitted. This pins the rule written at socketHolders (#2604): the boundary is the account, the
	// socket's cgroup and the secret, not every holder.
	t.Run("a holder whose open files cannot be read is not seen", func(t *testing.T) {
		before := len(r.refusals())
		if err := r.runClient(t, "env", heldEnv+"=nnp"); err != nil {
			t.Fatal(err)
		}
		select {
		case c := <-r.admitted:
			_ = c.Close()
		default:
			t.Fatalf("refused: %v", r.refusals()[before:])
		}
	})

	t.Run("device cgroup", func(t *testing.T) {
		systemdRun, err := exec.LookPath("systemd-run")
		if err != nil {
			t.Skip("no systemd-run")
		}
		var raw [6]byte
		_, _ = rand.Read(raw[:])
		unit := devicecg.Prefix + "adtest-" + hex.EncodeToString(raw[:])
		probe := exec.CommandContext(t.Context(), systemdRun, "--user", "--scope", "--quiet", "--unit", unit+"-probe", "true") // #nosec G204 -- systemd-run, fixed words
		if probe.Run() != nil {
			t.Skip("no systemd user manager to make a scope in")
		}
		for _, unit := range []string{unit, devicecg.KeeperPrefix + "adtest-" + hex.EncodeToString(raw[:])} { // a device, and what dials for one
			before := len(r.refusals())
			if err := r.runClient(t, systemdRun, "--user", "--scope", "--quiet", "--unit", unit); err != nil {
				t.Fatal(err)
			}
			got := r.refusals()
			if len(got) != before+1 || !strings.Contains(got[before].Error(), "device unit") {
				t.Fatalf("a peer in %s: %v", unit, got)
			}
		}
	})
}
