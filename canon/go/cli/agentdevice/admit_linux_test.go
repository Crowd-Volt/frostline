//go:build linux

package agentdevice

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/cli/rn"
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

	t.Run("device cgroup", func(t *testing.T) {
		systemdRun, err := exec.LookPath("systemd-run")
		if err != nil {
			t.Skip("no systemd-run")
		}
		var raw [6]byte
		_, _ = rand.Read(raw[:])
		unit := "ios-linux-app-adtest-" + hex.EncodeToString(raw[:])
		probe := exec.CommandContext(t.Context(), systemdRun, "--user", "--scope", "--quiet", "--unit", unit+"-probe", "true") // #nosec G204 -- systemd-run, fixed words
		if probe.Run() != nil {
			t.Skip("no systemd user manager to make a scope in")
		}
		before := len(r.refusals())
		if err := r.runClient(t, systemdRun, "--user", "--scope", "--quiet", "--unit", unit); err != nil {
			t.Fatal(err)
		}
		got := r.refusals()
		if len(got) != before+1 || !strings.Contains(got[before].Error(), "device unit") {
			t.Fatalf("a peer in a device scope: %v", got)
		}
	})
}
