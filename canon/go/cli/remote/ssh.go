package remote

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base32"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// SSH is how a context made by `frostline connect` reaches its box: the ssh destination as the person typed it (user@host or
// an alias of ~/.ssh/config, whose port, jump host and key apply as they do for ssh itself) and the three ssh options connect
// takes on its line. Every value is checked by Validate before it is saved, written into a script or put on an ssh line: none
// can start with - or hold a quote, a space or a shell character.
type SSH struct {
	Dest     string `json:"dest"`
	Jump     string `json:"jump,omitempty"`
	Identity string `json:"identity,omitempty"`
	Port     int    `json:"port,omitempty"`
}

// ErrSSH is a failure of the ssh leg of a connected context: ssh refused, or the box's answer over it was unreadable.
var ErrSSH = errors.New("ssh")

var (
	sshUserRE  = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$`)
	sshHostRE  = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}$`)
	sshIdentRE = regexp.MustCompile(`^[A-Za-z0-9_.~/][A-Za-z0-9_.~/+@-]{0,999}$`)
)

// SSHUsage is the shape connect takes.
const SSHUsage = "frostline connect [-p PORT] [-J JUMP] [-i KEY] [--name NAME] [--default-device DEVICE] [USER@]HOST"

// validDest reports whether d is [user@]host with a plain user and host (an alias, a name, an IPv4 or IPv6 address).
func validDest(d string) bool {
	user, host, hasUser := strings.Cut(d, "@")
	if !hasUser {
		user, host = "", d
	}
	if hasUser && !sshUserRE.MatchString(user) {
		return false
	}
	return validHost(host)
}

func validHost(h string) bool {
	if a, err := netip.ParseAddr(h); err == nil {
		return a.Zone() == ""
	}
	return sshHostRE.MatchString(h)
}

// validJump is ssh's -J list: [user@]host[:port] joined by commas.
func validJump(j string) bool {
	if j == "" || len(j) > 1024 {
		return false
	}
	for hop := range strings.SplitSeq(j, ",") {
		user, rest, hasUser := strings.Cut(hop, "@")
		if !hasUser {
			user, rest = "", hop
		}
		if hasUser && !sshUserRE.MatchString(user) {
			return false
		}
		host := rest
		if h, p, err := net.SplitHostPort(rest); err == nil {
			if n, perr := strconv.Atoi(p); perr != nil || n < 1 || n > 65535 || strconv.Itoa(n) != p {
				return false
			}
			host = h
		}
		if !validHost(host) {
			return false
		}
	}
	return true
}

// Validate checks every value before it reaches an ssh line or a script.
func (s *SSH) Validate() error {
	switch {
	case !validDest(s.Dest):
		return fmt.Errorf("%w: %q is not an ssh destination connect takes: [USER@]HOST, letters, digits and . _ - (an alias from ~/.ssh/config works)", ErrContext, truncate(s.Dest))
	case s.Port < 0 || s.Port > 65535:
		return fmt.Errorf("%w: -p takes a port, 1 to 65535", ErrContext)
	case s.Jump != "" && !validJump(s.Jump):
		return fmt.Errorf("%w: -J takes [USER@]HOST[:PORT] hops joined by commas (got %q); anything else goes in ~/.ssh/config", ErrContext, truncate(s.Jump))
	case s.Identity != "" && (!sshIdentRE.MatchString(s.Identity) || strings.Contains(s.Identity, "..")):
		return fmt.Errorf("%w: -i takes a key file path of letters, digits and . _ ~ / + @ - (got %q); put another in ~/.ssh/config", ErrContext, truncate(s.Identity))
	}
	return nil
}

// ParseSSH reads connect's ssh words: -p PORT, -J JUMP, -i KEY and one destination. The rest of connect's own flags come back
// in rest. Any other ssh option is refused with where it belongs.
func ParseSSH(args []string) (SSH, []string, error) {
	var s SSH
	var rest []string
	for i := 0; i < len(args); i++ {
		word := args[i]
		switch word {
		case "-p", "-J", "-i":
			if i+1 >= len(args) {
				return s, nil, fmt.Errorf("%w: %s takes a value", ErrContext, word)
			}
			i++
			value := args[i]
			switch word {
			case "-p":
				n, err := strconv.Atoi(value)
				if err != nil || n < 1 || n > 65535 || s.Port != 0 {
					return s, nil, fmt.Errorf("%w: -p takes one port, 1 to 65535", ErrContext)
				}
				s.Port = n
			case "-J":
				if s.Jump != "" {
					return s, nil, fmt.Errorf("%w: -J takes one list", ErrContext)
				}
				s.Jump = value
			default:
				if s.Identity != "" {
					return s, nil, fmt.Errorf("%w: -i takes one key", ErrContext)
				}
				s.Identity = value
			}
		case "--name", "--default-device":
			if i+1 >= len(args) {
				return s, nil, fmt.Errorf("%w: %s takes a value", ErrContext, word)
			}
			rest = append(rest, word, args[i+1])
			i++
		default:
			if strings.HasPrefix(word, "-") {
				return s, nil, fmt.Errorf("%w: connect takes -p, -J and -i; put other ssh options (%q) in ~/.ssh/config under Host", ErrContext, truncate(word))
			}
			if s.Dest != "" {
				return s, nil, fmt.Errorf("%w: connect takes one destination: %s", ErrContext, SSHUsage)
			}
			s.Dest = word
		}
	}
	if s.Dest == "" {
		return s, nil, fmt.Errorf("%w: name the box as you ssh to it: %s", ErrContext, SSHUsage)
	}
	if err := s.Validate(); err != nil {
		return s, nil, err
	}
	return s, rest, nil
}

// Words is the destination with its options as the person types them after `frostline connect`.
func (s *SSH) Words() []string {
	var w []string
	if s.Port != 0 {
		w = append(w, "-p", strconv.Itoa(s.Port))
	}
	if s.Jump != "" {
		w = append(w, "-J", s.Jump)
	}
	if s.Identity != "" {
		w = append(w, "-i", s.Identity)
	}
	return append(w, s.Dest)
}

// options are the ssh options every ssh line of a context carries, the destination's own after them. They keep ~/.ssh/config
// from turning the line into something else: no remote command, terminal, local command, agent, X11 or port forward of its own.
func (s *SSH) options() []string {
	o := []string{"-o", "RemoteCommand=none", "-o", "RequestTTY=no", "-o", "PermitLocalCommand=no", "-o", "ForwardAgent=no",
		"-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "LogLevel=ERROR"}
	if s.Port != 0 {
		o = append(o, "-p", strconv.Itoa(s.Port))
	}
	if s.Jump != "" {
		o = append(o, "-J", s.Jump)
	}
	if s.Identity != "" {
		o = append(o, "-i", expandHome(s.Identity))
	}
	return o
}

func expandHome(p string) string {
	if rest, ok := strings.CutPrefix(p, "~/"); ok {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, rest)
		}
	}
	return p
}

// sshProgram is the ssh client; a test points it elsewhere.
var sshProgram = "ssh"

// RemoteFrostline is the command the box runs for a connected context. The installer puts it on the PATH an ssh command sees
// (/usr/local/bin); a non-login shell of the box finds it there.
const RemoteFrostline = "frostline"

// socketLimit is the longest control socket path that works everywhere: macOS takes 103 bytes, and ssh adds a dot and 16
// random characters while it opens a master.
const socketLimit = 103 - 17

// key is the name of the context's ssh master: the same destination and options share one.
func (s *SSH) key() string {
	sum := sha256.Sum256([]byte(s.Dest + "\x00" + strconv.Itoa(s.Port) + "\x00" + s.Jump + "\x00" + s.Identity))
	return strings.ToLower(base32.StdEncoding.EncodeToString(sum[:]))[:12]
}

// SocketPath is the control socket of the context's ssh master: in a private ssh folder of the config directory, or, when that
// path is too long for a socket, in a private folder of /tmp named by the uid.
func (s *SSH) SocketPath(configDir string) (string, error) {
	dir := filepath.Join(configDir, "ssh")
	if len(filepath.Join(dir, s.key())) > socketLimit {
		dir = "/tmp/frostline-ssh-" + strconv.Itoa(os.Geteuid()) // not TMPDIR: a Mac's is itself too long
	}
	if err := privateDir(dir); err != nil {
		return "", err
	}
	return filepath.Join(dir, s.key()), nil
}

// privateDir makes dir (0700) when it is missing and checks it is a directory of this account's, 0700, not a link.
func privateDir(dir string) error {
	if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	return privateInfo(dir, info, true)
}

// Link is a context's way to its box over ssh: one ssh master per destination, kept 5 minutes after its last use, and one
// `ssh -W ADDR:PORT` through it for each connection, inside which TLS checks the box's pinned key as always.
type Link struct {
	addr  netip.AddrPort
	moved func(netip.AddrPort) error // saves a new address of the box's serve
	sock  string
	ssh   SSH
	pin   https.Pin
	mu    sync.Mutex
}

// handshakeLimit is how long TLS through a new leg may take before the master is taken for dead (the network dropped under
// it) and opened again once.
const handshakeLimit = 6 * time.Second

// NewLink prepares the ssh way to a box whose serve answers at addr with the key pin. moved, if set, saves a new address.
func NewLink(s *SSH, configDir string, addr netip.AddrPort, pin https.Pin, moved func(netip.AddrPort) error) (*Link, error) {
	if err := s.Validate(); err != nil {
		return nil, err
	}
	sock, err := s.SocketPath(configDir)
	if err != nil {
		return nil, err
	}
	return &Link{ssh: *s, sock: sock, addr: addr, pin: pin, moved: moved}, nil
}

// DialTLS opens one connection: master (opened when it is not there), a -W leg through it, TLS with the pinned key. A leg the
// box refuses asks the box where its serve is now (it may have moved); a handshake that hangs closes the master; either way
// it tries once more.
func (l *Link) DialTLS(ctx context.Context) (net.Conn, error) {
	var last error
	for attempt := range 2 {
		if err := l.Master(ctx); err != nil {
			return nil, dialFailed(err)
		}
		l.mu.Lock()
		addr := l.addr
		l.mu.Unlock()
		conn, legDone, err := l.leg(ctx, addr)
		if err != nil {
			return nil, dialFailed(err)
		}
		tconn := tls.Client(conn, https.ClientTLS(l.pin))
		hctx, cancel := context.WithTimeout(ctx, handshakeLimit)
		err = tconn.HandshakeContext(hctx)
		cancel()
		if err == nil {
			return tconn, nil
		}
		_ = conn.Close()
		if errors.Is(err, https.ErrPin) || ctx.Err() != nil || attempt == 1 {
			if errors.Is(err, https.ErrPin) {
				return nil, err
			}
			return nil, dialFailed(errors.Join(err, last))
		}
		if ended, why := legEnded(err, legDone); ended { // the box ended the leg: nothing listens at addr now
			last = why
			if werr := l.relocate(ctx); werr != nil {
				return nil, dialFailed(werr)
			}
		} else { // the leg hangs: the master's connection is dead
			last = err
			l.Close(ctx)
		}
	}
	return nil, dialFailed(last)
}

// legEnded reports a handshake that failed because ssh ended the leg (the box refused the forward), with ssh's words. A
// handshake that ran out of time did not see that: the master hangs.
func legEnded(handshake error, done <-chan error) (bool, error) {
	if errors.Is(handshake, context.DeadlineExceeded) {
		return false, nil
	}
	// the leg's ssh closed its end: it has ended even when the process is not reaped yet (a loaded machine)
	closed := errors.Is(handshake, io.EOF) || errors.Is(handshake, io.ErrUnexpectedEOF) ||
		errors.Is(handshake, syscall.ECONNRESET) || errors.Is(handshake, syscall.EPIPE)
	t := time.NewTimer(2 * time.Second)
	defer t.Stop()
	select {
	case why := <-done:
		return true, why
	case <-t.C:
		return closed, nil
	}
}

func dialFailed(err error) error {
	if errors.Is(err, https.ErrPin) || errors.Is(err, ErrServeKey) {
		return err
	}
	return &net.OpError{Op: "dial", Net: "ssh", Err: err}
}

// ErrServeKey is a box whose serve now shows another key than the one the context was connected with.
var ErrServeKey = errors.New("the box's serve shows another key than when this machine connected: run frostline connect again if you trust the change")

// relocate asks the box where its serve is (switching it on if it is off) and takes a new address with the same key.
func (l *Link) relocate(ctx context.Context) error {
	where, err := l.Where(ctx)
	if err != nil {
		return err
	}
	if where.Pin != l.pin {
		return ErrServeKey
	}
	l.mu.Lock()
	moved := where.Addr != l.addr
	l.addr = where.Addr
	l.mu.Unlock()
	if moved && l.moved != nil {
		return l.moved(where.Addr)
	}
	return nil
}

// Close ends the master of this link's destination (another context with the same destination opens it again). It runs when
// ctx has ended too: a dead master is closed either way.
func (l *Link) Close(ctx context.Context) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, sshProgram, "-S", l.sock, "-O", "exit", "--", l.ssh.Dest) // #nosec G204 -- validated destination
	cmd.WaitDelay = time.Second
	_ = cmd.Run()
	_ = os.Remove(l.sock)
}

// Master opens the master when none answers on the socket. In a terminal ssh may ask for a passphrase or a new host key there;
// without one ssh is told never to ask (BatchMode), so a background caller fails at once with ssh's reason.
func (l *Link) Master(ctx context.Context) error {
	check := exec.CommandContext(ctx, sshProgram, "-S", l.sock, "-O", "check", "--", l.ssh.Dest) // #nosec G204 -- validated destination
	check.WaitDelay = time.Second
	if check.Run() == nil {
		return nil
	}
	if err := os.Remove(l.sock); err != nil && !errors.Is(err, fs.ErrNotExist) { // a dead master's socket, in a folder of ours
		return fmt.Errorf("%w: %w", ErrSSH, err)
	}
	args := []string{"-M", "-N", "-f", "-S", l.sock, "-o", "ControlPersist=5m", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
		"-o", "ConnectTimeout=15"}
	interactive := canAsk()
	if !interactive {
		args = append(args, "-o", "BatchMode=yes")
	}
	args = append(append(args, l.ssh.options()...), "--", l.ssh.Dest)
	cmd := exec.CommandContext(ctx, sshProgram, args...) // #nosec G204 -- validated destination and options
	var stderr bytes.Buffer
	cmd.Stderr = &limitWriter{w: &stderr, n: 4 << 10}
	cmd.WaitDelay = time.Second // ssh -f leaves its daemon holding nothing of ours, but never wait on it
	if err := cmd.Run(); err != nil {
		said := strings.TrimSpace(stderr.String())
		if said == "" {
			said = err.Error()
		}
		if !interactive && askedSomething(said) {
			said += " (no terminal here to answer ssh: run frostline connect " + observe.ShellWords(l.ssh.Words()) + " in a terminal, or add the key to ssh-agent)"
		}
		return fmt.Errorf("%w %s: %s", ErrSSH, l.ssh.Dest, said)
	}
	return nil
}

// askedSomething reports an ssh failure a person could have answered at a terminal: a key's passphrase, a password, a new
// host key.
func askedSomething(said string) bool {
	for _, s := range []string{"Permission denied", "Host key verification failed", "passphrase", "password"} {
		if strings.Contains(said, s) {
			return true
		}
	}
	return false
}

// canAsk reports whether ssh can ask the person something: this process has a terminal.
func canAsk() bool {
	f, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	if err != nil {
		return false
	}
	_ = f.Close()
	return true
}

// leg starts `ssh -W addr` through the master on one end of a socket pair and returns the other end. done receives the leg's
// end once ssh exits. The leg has its own process group, so a ^C at the terminal reaches the front (which ends the call in
// order), not the leg.
func (l *Link) leg(ctx context.Context, addr netip.AddrPort) (net.Conn, <-chan error, error) {
	syscall.ForkLock.RLock() // close-on-exec before another goroutine can fork (macOS has no SOCK_CLOEXEC)
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err == nil {
		syscall.CloseOnExec(fds[0])
		syscall.CloseOnExec(fds[1])
	}
	syscall.ForkLock.RUnlock()
	if err != nil {
		return nil, nil, fmt.Errorf("%w: %w", ErrSSH, err)
	}
	mine, theirs := os.NewFile(uintptr(fds[0]), "ssh-leg"), os.NewFile(uintptr(fds[1]), "ssh-leg")
	args := append([]string{"-S", l.sock, "-o", "ControlMaster=no", "-o", "BatchMode=yes"}, l.ssh.options()...)
	args = append(args, "-W", addr.String(), "--", l.ssh.Dest)
	// The leg outlives the dial's context: it is the connection. legConn.Close ends it.
	cmd := exec.CommandContext(context.WithoutCancel(ctx), sshProgram, args...) // #nosec G204 -- validated destination; the address is a literal IP and port
	var stderr bytes.Buffer
	cmd.Stdin, cmd.Stdout, cmd.Stderr = theirs, theirs, &limitWriter{w: &stderr, n: 2 << 10}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err = cmd.Start(); err != nil {
		_, _ = mine.Close(), theirs.Close()
		return nil, nil, fmt.Errorf("%w: start ssh: %w", ErrSSH, err)
	}
	_ = theirs.Close()
	conn, err := net.FileConn(mine)
	_ = mine.Close()
	if err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return nil, nil, fmt.Errorf("%w: %w", ErrSSH, err)
	}
	done := make(chan error, 1)
	go func() {
		werr := cmd.Wait()
		if werr == nil {
			werr = errors.New("ssh exited")
		}
		done <- fmt.Errorf("%w: the box ended the connection to its serve at %s: %s: %w", ErrSSH, addr, strings.TrimSpace(stderr.String()), werr)
	}()
	return &legConn{Conn: conn, cmd: cmd, done: done}, done, nil
}

// legConn ends its ssh leg with it: closing the socket is EOF to ssh, which then exits; a leg that does not within a second is
// killed by its own PID.
type legConn struct {
	net.Conn
	cmd  *exec.Cmd
	done <-chan error
	once sync.Once
}

func (c *legConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(func() {
		go func() {
			t := time.NewTimer(time.Second)
			defer t.Stop()
			select {
			case <-c.done:
			case <-t.C:
				_ = c.cmd.Process.Kill()
			}
		}()
	})
	return err //nolint:wrapcheck // the connection's own error
}

// Where is the box's answer to `frostline _connect where`: the address its serve listens on and the pin of its key.
type Where struct {
	Addr netip.AddrPort
	Pin  https.Pin
}

// ConnectMarker starts the one line of the box's answers that is read: a shell that prints on stdout as it starts (a banner,
// a .bashrc) only adds lines before it.
const ConnectMarker = "frostline-connect "

// ConnectAnswer is that line's JSON.
type ConnectAnswer struct {
	Addr   string `json:"addr"`
	Pin    string `json:"pin"`
	Invite string `json:"invite,omitempty"`
}

// ParseAnswer reads the box's answer: the last marked line. The address must be a literal IP and a port (never a name, never
// an ssh option) and the pin the curl spelling.
func ParseAnswer(out []byte) (ConnectAnswer, Where, error) {
	var line string
	for l := range strings.SplitSeq(string(out), "\n") {
		if rest, ok := strings.CutPrefix(strings.TrimRight(l, "\r"), ConnectMarker); ok {
			line = rest
		}
	}
	var a ConnectAnswer
	var w Where
	if line == "" {
		return a, w, fmt.Errorf("%w: the box gave no answer; is Frostline installed there for this account (ssh BOX frostline version)?", ErrSSH)
	}
	dec := json.NewDecoder(strings.NewReader(line))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&a); err != nil {
		return a, w, fmt.Errorf("%w: the box's answer is unreadable", ErrSSH)
	}
	addr, err := netip.ParseAddrPort(a.Addr)
	if err != nil || addr.Port() == 0 || addr.Addr().Zone() != "" || !addr.Addr().IsValid() || strings.HasPrefix(a.Addr, "-") {
		return a, w, fmt.Errorf("%w: the box answered an address that is not an IP and a port (%q)", ErrSSH, truncate(a.Addr))
	}
	pin, err := https.ParsePin(a.Pin)
	if err != nil {
		return a, w, fmt.Errorf("%w: the box answered an unreadable key pin", ErrSSH)
	}
	return a, Where{Addr: netip.AddrPortFrom(addr.Addr().Unmap(), addr.Port()), Pin: pin}, nil
}

// Where asks the box over the master where its serve is.
func (l *Link) Where(ctx context.Context) (Where, error) {
	out, err := l.Run(ctx, "_connect", "where")
	if err != nil {
		return Where{}, err
	}
	_, w, err := ParseAnswer(out)
	return w, err
}

// Run runs `frostline WORDS` on the box through the master and returns what it wrote on stdout (at most 64 KiB). The words
// are fixed verbs and checked names: ssh hands them to the box's shell, which splits them again.
func (l *Link) Run(ctx context.Context, words ...string) ([]byte, error) {
	for _, w := range words {
		if !plainWord(w) {
			return nil, fmt.Errorf("%w: %q cannot go on an ssh command line", ErrSSH, truncate(w))
		}
	}
	args := append([]string{"-S", l.sock, "-o", "ControlMaster=no", "-o", "BatchMode=yes", "-T"}, l.ssh.options()...)
	args = append(append(args, "--", l.ssh.Dest, RemoteFrostline), words...)
	cmd := exec.CommandContext(ctx, sshProgram, args...) // #nosec G204 -- validated destination, plain words
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &limitWriter{w: &stdout, n: 64 << 10}, &limitWriter{w: &stderr, n: 8 << 10}
	cmd.WaitDelay = time.Second
	err := cmd.Run()
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit) && exit.ExitCode() == 127:
		return nil, fmt.Errorf("%w: the box has no frostline on the PATH of an ssh command (%s)", ErrSSH, strings.TrimSpace(stderr.String()))
	case err != nil:
		return stdout.Bytes(), &BoxRefusal{Said: boxSaid(stdout.Bytes(), stderr.Bytes()), Err: err}
	}
	return stdout.Bytes(), nil
}

// BoxRefusal is a frostline command on the box that ran and failed: Said is what it said.
type BoxRefusal struct {
	Err  error
	Said string
}

func (e *BoxRefusal) Error() string { return "the box said: " + e.Said }

func (e *BoxRefusal) Unwrap() error { return e.Err }

// boxSaid is the box's own refusal: the message of its JSON error, else its last stderr line.
func boxSaid(stdout, stderr []byte) string {
	for l := range strings.SplitSeq(string(stdout), "\n") {
		var refusal struct {
			Message string `json:"message"`
			nextstep.Said
			OK bool `json:"ok"`
		}
		if json.Unmarshal([]byte(l), &refusal) == nil && refusal.Message != "" && !refusal.OK {
			if refusal.Next != "" {
				return refusal.Message + " (next, on the box: " + refusal.Next + ")"
			}
			if refusal.Hint != "" {
				return refusal.Message + " (" + refusal.Hint + ")"
			}
			return refusal.Message
		}
	}
	lines := strings.Split(strings.TrimSpace(string(stderr)), "\n")
	return strings.TrimSpace(lines[len(lines)-1])
}

func plainWord(w string) bool {
	if w == "" || strings.HasPrefix(w, "-") && w != "--json" {
		return false
	}
	for _, c := range w {
		if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '_' && c != '-' && c != '.' {
			return false
		}
	}
	return true
}

// limitWriter keeps the first n bytes and drops the rest.
type limitWriter struct {
	w io.Writer
	n int
}

func (l *limitWriter) Write(p []byte) (int, error) {
	if l.n > 0 {
		keep := p
		if len(keep) > l.n {
			keep = keep[:l.n]
		}
		l.n -= len(keep)
		_, _ = l.w.Write(keep)
	}
	return len(p), nil
}
