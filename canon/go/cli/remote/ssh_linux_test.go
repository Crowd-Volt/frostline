package remote

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
)

// TestMain lets the test binary stand in for ssh: with FAKE_SSH_DIR set it does what the lines Link writes ask of ssh, with
// files in that folder for the master and the box's answers.
func TestMain(m *testing.M) {
	if dir := os.Getenv("FAKE_SSH_DIR"); dir != "" {
		os.Exit(fakeSSH(dir, os.Args[1:]))
	}
	os.Exit(m.Run())
}

// fakeSSH: -O check answers whether the master file exists, -O exit removes it, -M makes it (unless dir/refuse says why
// not), -W ADDR joins stdio to ADDR (refused while there is no master), and a command after the destination prints dir/answer.
// Every line is logged to dir/log.
func fakeSSH(dir string, args []string) int {
	f, _ := os.OpenFile(filepath.Join(dir, "log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600) //nolint:gosec // G304: the stand-in's own folder
	_, _ = fmt.Fprintln(f, strings.Join(args, " "))
	_ = f.Close()
	master := filepath.Join(dir, "master")
	at := slices.Index(args, "--")
	if at < 0 {
		return 255
	}
	opts, after := args[:at], args[at+2:]
	_, up := os.Stat(master)
	switch {
	case slices.Contains(opts, "-O") && slices.Contains(opts, "check"):
		if up != nil {
			return 255
		}
		return 0
	case slices.Contains(opts, "-O"):
		_ = os.Remove(master)
		return 0
	case slices.Contains(opts, "-M"):
		if why, err := os.ReadFile(filepath.Join(dir, "refuse")); err == nil { //nolint:gosec // G304: the stand-in's own folder
			_, _ = os.Stderr.Write(why)
			return 255
		}
		_ = os.WriteFile(master, nil, 0o600)
		return 0
	case slices.Contains(opts, "-W"):
		if up != nil {
			return 255
		}
		conn, err := (&net.Dialer{}).DialContext(context.Background(), "tcp", opts[slices.Index(opts, "-W")+1])
		if err != nil {
			_, _ = fmt.Fprintln(os.Stderr, "channel 0: open failed: connect failed: Connection refused")
			return 255
		}
		go func() {
			_, _ = io.Copy(conn, os.Stdin)
			if tcp, ok := conn.(*net.TCPConn); ok {
				_ = tcp.CloseWrite()
			}
		}()
		_, _ = io.Copy(os.Stdout, conn)
		return 0
	case len(after) > 0:
		answer, _ := os.ReadFile(filepath.Join(dir, "answer")) //nolint:gosec // G304: the stand-in's own folder
		_, _ = os.Stdout.Write(answer)
		return 0
	}
	return 255
}

// tlsBox is a TLS server with a fresh key: one handshake per connection.
func tlsBox(t *testing.T) (netip.AddrPort, https.Pin, func()) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	l, err := tls.Listen("tcp", "127.0.0.1:0", https.ServerTLS(&id.Cert))
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		for {
			c, aerr := l.Accept()
			if aerr != nil {
				return
			}
			if tc, ok := c.(*tls.Conn); ok {
				_ = tc.HandshakeContext(context.Background())
			}
			_ = c.Close()
		}
	}()
	return netip.MustParseAddrPort(l.Addr().String()), id.Pin, func() { _ = l.Close() }
}

func fakeLink(t *testing.T, addr netip.AddrPort, pin https.Pin, moved func(netip.AddrPort) error) (*Link, string) {
	t.Helper()
	dir := t.TempDir()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	old := sshProgram
	sshProgram = exe
	t.Cleanup(func() { sshProgram = old })
	t.Setenv("FAKE_SSH_DIR", dir)
	link, err := NewLink(&SSH{Dest: "you@box"}, t.TempDir(), addr, pin, moved)
	if err != nil {
		t.Fatal(err)
	}
	return link, dir
}

func where(addr netip.AddrPort, pin https.Pin) string {
	return "Welcome to the box\n" + ConnectMarker + `{"addr":"` + addr.String() + `","pin":"` + pin.String() + `"}` + "\n"
}

// A first dial opens the master, then the leg; TLS checks the pin through it.
func TestLinkDialsThroughTheMaster(t *testing.T) {
	addr, pin, stop := tlsBox(t)
	defer stop()
	link, dir := fakeLink(t, addr, pin, nil)
	conn, err := link.DialTLS(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	_ = conn.Close()
	log, _ := os.ReadFile(filepath.Join(dir, "log")) //nolint:gosec // G304: the stand-in's own folder
	for _, want := range []string{"-O check -- you@box", "-M -N -f", "-W " + addr.String() + " -- you@box", "ClearAllForwardings=yes", "RemoteCommand=none"} {
		if !strings.Contains(string(log), want) {
			t.Fatalf("no %q in\n%s", want, log)
		}
	}
	if _, err = link.DialTLS(t.Context()); err != nil { // the master is up: no second -M
		t.Fatal(err)
	}
	log, _ = os.ReadFile(filepath.Join(dir, "log")) //nolint:gosec // G304: the stand-in's own folder
	if strings.Count(string(log), "-M -N -f") != 1 {
		t.Fatalf("two masters:\n%s", log)
	}
}

// The serve moved (a restart on another port): the leg is refused, the box says where it is now, the context is told, the
// second dial works. The same key is the check that it is the same serve.
func TestLinkFollowsAServeThatMoved(t *testing.T) {
	addr, pin, stop := tlsBox(t)
	defer stop()
	gone := netip.MustParseAddrPort("127.0.0.1:1")
	var saved []netip.AddrPort
	link, dir := fakeLink(t, gone, pin, func(a netip.AddrPort) error { saved = append(saved, a); return nil })
	if err := os.WriteFile(filepath.Join(dir, "answer"), []byte(where(addr, pin)), 0o600); err != nil {
		t.Fatal(err)
	}
	conn, err := link.DialTLS(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	_ = conn.Close()
	if !slices.Equal(saved, []netip.AddrPort{addr}) {
		t.Fatalf("saved %v", saved)
	}
}

// Another key behind the new address stops with a clear message, and nothing is saved.
func TestLinkRefusesAChangedKey(t *testing.T) {
	addr, _, stop := tlsBox(t)
	defer stop()
	var saved []netip.AddrPort
	link, dir := fakeLink(t, netip.MustParseAddrPort("127.0.0.1:1"), https.Pin{7}, func(a netip.AddrPort) error { saved = append(saved, a); return nil })
	if err := os.WriteFile(filepath.Join(dir, "answer"), []byte(where(addr, https.Pin{8})), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := link.DialTLS(t.Context()); !errors.Is(err, ErrServeKey) || len(saved) != 0 {
		t.Fatalf("err %v saved %v", err, saved)
	}
	// the right address but another key on it: the pin refuses it
	link.addr = addr
	if _, err := link.DialTLS(t.Context()); !errors.Is(err, https.ErrPin) {
		t.Fatalf("err %v", err)
	}
}

// A master ssh cannot open says ssh's reason; with no terminal, how to fix it.
func TestLinkSaysWhySSHFailed(t *testing.T) {
	link, dir := fakeLink(t, netip.MustParseAddrPort("127.0.0.1:1"), https.Pin{7}, nil)
	if err := os.WriteFile(filepath.Join(dir, "refuse"), []byte("you@box: Permission denied (publickey).\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := link.DialTLS(t.Context())
	var op *net.OpError
	if !errors.As(err, &op) || op.Op != "dial" || !strings.Contains(err.Error(), "Permission denied (publickey)") {
		t.Fatalf("err %v", err)
	}
}

// Every value that reaches an ssh line or the installer is a plain word: nothing can become an ssh option or a command.
func TestSSHRefusesHostileValues(t *testing.T) {
	good := []SSH{{Dest: "box"}, {Dest: "you@box.example.com"}, {Dest: "you@192.0.2.4", Port: 2222}, {Dest: "you@::1"},
		{Dest: "you@box", Jump: "me@jump:2200,other"}, {Dest: "lab", Identity: "~/.ssh/id_ed25519"}, {Dest: "a_b-c.d@e_f"}}
	for _, s := range good {
		if err := s.Validate(); err != nil {
			t.Errorf("%+v: %v", s, err)
		}
	}
	for _, bad := range []string{"-oProxyCommand=id", "you@-oProxyCommand=id", "-", "a b", "a;b", "a'b", "$(id)", "`id`", "a\nb", "you@", "@box",
		"you@box:22", "ssh://you@box", "you@box/x", "you@@box", "you@fe80::1%eth0", "y\x00u@box", "you@b|x", "-p", strings.Repeat("a", 300)} {
		if err := (&SSH{Dest: bad}).Validate(); err == nil {
			t.Errorf("destination %q taken", bad)
		}
	}
	for _, bad := range []string{"-oProxyCommand=id", "a b", "jump;id", "jump:0", "jump:x", "jump:22:33", "j,-x", ",", "you@-x"} {
		if err := (&SSH{Dest: "box", Jump: bad}).Validate(); err == nil {
			t.Errorf("jump %q taken", bad)
		}
	}
	for _, bad := range []string{"-key", "a b", "k'ey", "$(id)", "../../x", "k;ey", "k\ney"} {
		if err := (&SSH{Dest: "box", Identity: bad}).Validate(); err == nil {
			t.Errorf("key %q taken", bad)
		}
	}
	for _, args := range [][]string{{"-o", "ProxyCommand=id", "box"}, {"-oProxyCommand=id", "box"}, {"-L", "1:a:2", "box"}, {"box", "other"},
		{"-p", "0", "box"}, {"-p", "x", "box"}, {"-p"}, {}, {"-p", "22", "-p", "23", "box"}, {"--", "box"}, {"box", "--name"}} {
		if _, _, err := ParseSSH(args); err == nil {
			t.Errorf("args %q taken", args)
		}
	}
	s, rest, err := ParseSSH([]string{"-p", "2222", "-J", "jump", "-i", "~/.ssh/k", "--name", "lab", "you@box"})
	if err != nil || s != (SSH{Dest: "you@box", Port: 2222, Jump: "jump", Identity: "~/.ssh/k"}) || !slices.Equal(rest, []string{"--name", "lab"}) {
		t.Fatalf("%+v %q %v", s, rest, err)
	}
	if !slices.Equal(s.Words(), []string{"-p", "2222", "-J", "jump", "-i", "~/.ssh/k", "you@box"}) {
		t.Fatalf("words %q", s.Words())
	}
	link := &Link{ssh: SSH{Dest: "box"}}
	if _, err = link.Run(context.Background(), "token", "revoke", "a;b"); err == nil {
		t.Fatal("a shell word went on the ssh line")
	}
}

// The box's answer is the last marked line; what a shell prints before it is ignored, and the address is a literal IP and a port.
func TestParseAnswer(t *testing.T) {
	pin := https.Pin{1}
	_, w, err := ParseAnswer([]byte("motd\n" + ConnectMarker + `{"addr":"1.2.3.4:1","pin":"x"}` + "\n" + where(netip.MustParseAddrPort("[::ffff:100.64.1.2]:7400"), pin)))
	if err != nil || w.Addr != netip.MustParseAddrPort("100.64.1.2:7400") || w.Pin != pin {
		t.Fatalf("%+v %v", w, err)
	}
	for _, addr := range []string{"box:7400", "-oProxyCommand=x:1", "127.0.0.1:0", "127.0.0.1", "[fe80::1%eth0]:7400", "127.0.0.1:7400 -x", ""} {
		line := ConnectMarker + `{"addr":"` + addr + `","pin":"` + pin.String() + `"}`
		if _, _, err = ParseAnswer([]byte(line)); err == nil {
			t.Errorf("address %q taken", addr)
		}
	}
	for _, line := range []string{"", "nothing marked", ConnectMarker + "{", ConnectMarker + `{"addr":"127.0.0.1:1","pin":"sha256//x"}`,
		ConnectMarker + `{"addr":"127.0.0.1:1","pin":"` + pin.String() + `","extra":1}`} {
		if _, _, err = ParseAnswer([]byte(line)); err == nil {
			t.Errorf("answer %q taken", line)
		}
	}
}

// A long HOME (a deep config folder) moves the socket to a private folder of /tmp: macOS takes 103 bytes, ssh adds 17.
func TestSocketPathStaysShort(t *testing.T) {
	short, err := os.MkdirTemp("/tmp", "fls") // t.TempDir is too long under pr_check's own TMPDIR
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(short) })
	s := &SSH{Dest: "you@box"}
	p, err := s.SocketPath(short)
	if err != nil || !strings.HasPrefix(p, filepath.Join(short, "ssh")+"/") {
		t.Fatalf("%s %v", p, err)
	}
	long := filepath.Join(t.TempDir(), strings.Repeat("h", 120), ".config", "frostline")
	if err = os.MkdirAll(long, 0o700); err != nil {
		t.Fatal(err)
	}
	p, err = s.SocketPath(long)
	if err != nil || len(p) > socketLimit || !strings.HasPrefix(p, "/tmp/frostline-ssh-") {
		t.Fatalf("%s (%d) %v", p, len(p), err)
	}
	info, err := os.Lstat(filepath.Dir(p))
	if err != nil || info.Mode() != os.ModeDir|0o700 {
		t.Fatalf("%v %v", info, err)
	}
	if q, _ := (&SSH{Dest: "you@box", Port: 2}).SocketPath(short); q == p || filepath.Base(q) == filepath.Base(p) {
		t.Fatal("two destinations share a master")
	}
}

// `context rm` of a connected box revokes its token over ssh; when it cannot (ssh refused, no terminal for a key), it says the
// token is still valid, until when, and the exact line that ends it.
func TestForgetSaysWhatItCouldNotRevoke(t *testing.T) {
	_, dir := fakeLink(t, netip.AddrPort{}, https.Pin{}, nil)
	store, _ := newStore(t)
	connected := &Context{Name: "box", URL: "https://127.0.0.1:7400", Pin: pin, SSH: &SSH{Dest: "you@box", Port: 2222},
		TokenName: "laptop-x", Expires: time.Date(2030, 1, 2, 0, 0, 0, 0, time.UTC).Unix()}
	if err := store.Save(connected, "tok"); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "refuse"), []byte("you@box: Permission denied (publickey).\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	got, err := store.Forget(t.Context(), "box")
	want := "its token laptop-x on the box could NOT be revoked and is still valid until 2030-01-02: run ssh -p 2222 you@box frostline token revoke laptop-x"
	if err != nil || !got.Connected || got.Revoked || got.Left != want {
		t.Fatalf("%+v %v", got, err)
	}
	if _, err = store.Get("box"); err == nil {
		t.Fatal("the context is still saved")
	}

	if err = os.Remove(filepath.Join(dir, "refuse")); err != nil {
		t.Fatal(err)
	}
	if err = store.Save(connected, "tok"); err != nil {
		t.Fatal(err)
	}
	if got, err = store.Forget(t.Context(), "box"); err != nil || !got.Revoked || got.Left != "" {
		t.Fatalf("%+v %v", got, err)
	}
	log, _ := os.ReadFile(filepath.Join(dir, "log")) //nolint:gosec // G304: the stand-in's own folder
	if !strings.Contains(string(log), "frostline token revoke laptop-x") {
		t.Fatalf("no revoke on the box:\n%s", log)
	}
}

// A leg whose ssh closed its end has ended, even while a loaded machine has not reaped the process yet; a handshake that
// timed out is a hung master instead.
func TestLegEndedOnAClosedLegBeforeTheProcessIsReaped(t *testing.T) {
	never := make(chan error)
	for _, err := range []error{&net.OpError{Op: "read", Err: syscall.ECONNRESET}, io.EOF, fmt.Errorf("tls: %w", io.ErrUnexpectedEOF)} {
		if ended, _ := legEnded(err, never); !ended {
			t.Errorf("%v: not ended", err)
		}
	}
	if ended, _ := legEnded(errors.New("tls: handshake failure"), never); ended {
		t.Error("an unknown error counted as an ended leg without ssh's word")
	}
	if ended, _ := legEnded(context.DeadlineExceeded, never); ended {
		t.Error("a hung handshake counted as an ended leg")
	}
}

// CloseSSH ends the ssh master a connected box's calls opened; a direct context has none to end.
func TestCloseSSHEndsTheMasterOnlyOfAConnectedBox(t *testing.T) {
	(&Caller{}).CloseSSH(t.Context())
	addr, pin, stop := tlsBox(t)
	defer stop()
	link, dir := fakeLink(t, addr, pin, nil)
	if err := link.Master(t.Context()); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "master")); err != nil {
		t.Fatalf("no master was opened: %v", err)
	}
	(&Caller{link: link}).CloseSSH(t.Context())
	if _, err := os.Stat(filepath.Join(dir, "master")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the master is still there: %v", err)
	}
}
