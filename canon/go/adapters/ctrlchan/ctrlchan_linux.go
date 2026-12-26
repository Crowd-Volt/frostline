// Package ctrlchan holds the core's control channels to the device supervisors. A channel is the core's end of an AF_UNIX
// SOCK_SEQPACKET socketpair whose other end only that supervisor holds: the core step that started it made the pair, passed
// the supervisor its end at spawn and returned this end on the step's return socket (pyruntime.Runner), named by the
// supervisor's pid and pidfs inode. Holding the channel is the authentication: nothing reads /proc, nothing listens.
//
// A connection is a new stream socketpair, one end attached on the channel (one byte and the descriptor), the other the
// caller's. The supervisor says on the channel when its server runs ('U') and when it stopped ('D'): a Dial while it does not
// serve fails at once instead of waiting on a supervisor still in Python.
//
// The core keeps every channel in systemd's file descriptor store (FDSTORE=1, FDNAME=sv-PID-INO): a restarted core adopts
// them (Adopt), and systemd drops a stored channel when the supervisor's end closes. Only the unit's main process can store
// (NotifyAccess=main) or be handed them.
package ctrlchan

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
)

// Message bytes of the channel (resident-worker ctrlserver.go).
const (
	attachByte  = 'A'
	servingByte = 'U'
	stoppedByte = 'D'
	soDomain    = 39 // SO_DOMAIN
	msgNoSignal = 0x4000
	namePrefix  = "sv-"
)

var (
	// ErrNoChannel means the core holds no channel to that supervisor (no core step started it, or it ended).
	ErrNoChannel = errors.New("no control channel to this supervisor")
	// ErrNotServing means the supervisor's control server is not running now (it is in Python).
	ErrNotServing = errors.New("the supervisor's control server is not running")
)

// ID names a supervisor: its pid and its pidfs inode (the session record's supervisor_pid and supervisor_ino).
type ID struct {
	Ino uint64
	PID int32
}

func (id ID) name() string { return fmt.Sprintf("%s%d-%d", namePrefix, id.PID, id.Ino) }

type channel struct {
	status  *net.UnixConn // a duplicate the watcher reads the supervisor's status bytes on (the runtime poller)
	up      chan struct{} // closed while the supervisor serves
	fd      int           // the registry's descriptor: attach messages go out on it, the fd store holds a copy
	mu      sync.Mutex
	serving bool
	gone    bool
}

// Registry is the core's channels. The zero value is not usable: New.
type Registry struct {
	byID    map[ID]*channel
	onError func(string, error)
	notify  string // NOTIFY_SOCKET, or "": no fd store
	mu      sync.Mutex
}

// New is a registry that stores its channels in the fd store at notify (the unit's NOTIFY_SOCKET; "" for none).
func New(notify string, onError func(string, error)) *Registry {
	if onError == nil {
		onError = func(string, error) {}
	}
	return &Registry{notify: notify, byID: map[ID]*channel{}, onError: onError}
}

// core is the core process's registry (ForCore), nil elsewhere.
var core atomic.Pointer[Registry] //nolint:gochecknoglobals // the one registry of the core process

// ForCore makes the core process's registry: its channels live in the unit's fd store (NOTIFY_SOCKET), and every
// hostfacts.ControlEndpoint dials through it (Core).
func ForCore(log *slog.Logger) *Registry {
	r := New(os.Getenv("NOTIFY_SOCKET"), func(what string, err error) { log.Warn(what, "err", err) })
	core.Store(r)
	return r
}

// Core is the core process's registry, or nil in a process that holds no channels.
func Core() *Registry { return core.Load() }

// IsChannel reports whether fd is an AF_UNIX SOCK_SEQPACKET socket.
func IsChannel(fd int) bool { return socketIs(fd, syscall.SOCK_SEQPACKET) }

func socketIs(fd, typ int) bool {
	domain, err := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, soDomain)
	if err != nil || domain != syscall.AF_UNIX {
		return false
	}
	t, err := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_TYPE)
	return err == nil && t == typ
}

// Bind takes fd (close-on-exec) as the channel to id: stored in the fd store, watched until the supervisor's end closes.
// A second channel for the same id replaces the first. fd is the registry's from here, refused or not.
func (r *Registry) Bind(id ID, fd int) error {
	return r.bind(id, fd, false, true)
}

func (r *Registry) bind(id ID, fd int, serving, store bool) error {
	if id.PID <= 0 || id.Ino == 0 || !IsChannel(fd) {
		_ = syscall.Close(fd)
		return fmt.Errorf("refused a control channel for %d/%d", id.PID, id.Ino)
	}
	syscall.CloseOnExec(fd)
	status, err := statusConn(fd)
	if err != nil {
		_ = syscall.Close(fd)
		return err
	}
	c := &channel{fd: fd, status: status}
	c.serve(serving)
	r.mu.Lock()
	old := r.byID[id]
	r.byID[id] = c
	r.mu.Unlock()
	if old != nil {
		r.drop(id, old, store) // a stored channel of the same name goes first: a store keeps duplicates
	}
	if store && r.notify != "" {
		if err := sdNotify(r.notify, "FDSTORE=1\nFDNAME="+id.name()+"\n", fd); err != nil {
			r.onError("store a control channel", err)
		}
	}
	go r.watch(id, c)
	return nil
}

func statusConn(fd int) (*net.UnixConn, error) {
	dup, _, errno := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_DUPFD_CLOEXEC, 3)
	if errno != 0 {
		return nil, fmt.Errorf("control channel: %w", errno)
	}
	f := os.NewFile(dup, "control-channel")
	conn, err := net.FileConn(f)
	_ = f.Close()
	if err != nil {
		return nil, fmt.Errorf("control channel: %w", err)
	}
	uc, ok := conn.(*net.UnixConn)
	if !ok {
		_ = conn.Close()
		return nil, errors.New("control channel is not a unix socket")
	}
	return uc, nil
}

// watch reads the supervisor's status bytes until its end closes, then drops the channel.
func (r *Registry) watch(id ID, c *channel) {
	buf := make([]byte, 8)
	for {
		n, err := c.status.Read(buf)
		if err != nil || n == 0 {
			break
		}
		c.mu.Lock()
		switch buf[n-1] {
		case servingByte:
			c.serve(true)
		case stoppedByte:
			c.serve(false)
		}
		c.mu.Unlock()
	}
	r.mu.Lock()
	mine := r.byID[id] == c
	if mine {
		delete(r.byID, id)
	}
	r.mu.Unlock()
	r.drop(id, c, mine)
}

// drop closes c once; unstore removes its name from the fd store too (systemd also drops a stored channel by itself once
// the supervisor's end closes).
func (r *Registry) drop(id ID, c *channel, unstore bool) {
	c.mu.Lock()
	if c.gone {
		c.mu.Unlock()
		return
	}
	c.gone = true
	_ = c.status.Close() // ends the watcher's read
	_ = syscall.Close(c.fd)
	c.mu.Unlock()
	if unstore && r.notify != "" {
		_ = sdNotify(r.notify, "FDSTOREREMOVE=1\nFDNAME="+id.name()+"\n", -1)
	}
}

// Serving is closed while id's control server serves; nil when the core holds no channel to that supervisor.
func (r *Registry) Serving(id ID) <-chan struct{} {
	if r == nil {
		return nil
	}
	r.mu.Lock()
	c := r.byID[id]
	r.mu.Unlock()
	if c == nil {
		return nil
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.up
}

// serve notes what the supervisor said of its server. The caller holds c.mu, or nobody else has c yet.
func (c *channel) serve(on bool) {
	switch {
	case c.up == nil:
		c.up = make(chan struct{})
		if on {
			close(c.up)
		}
	case on && !c.serving:
		close(c.up)
	case !on && c.serving:
		c.up = make(chan struct{})
	}
	c.serving = on
}

// Dial attaches a new connection on id's channel and returns the core's end.
func (r *Registry) Dial(ctx context.Context, id ID) (net.Conn, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("control connection: %w", err)
	}
	r.mu.Lock()
	c := r.byID[id]
	r.mu.Unlock()
	if c == nil {
		return nil, ErrNoChannel
	}
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("control connection: %w", err)
	}
	c.mu.Lock()
	switch {
	case c.gone:
		err = ErrNoChannel
	case !c.serving:
		err = ErrNotServing
	default:
		// never blocks: a supervisor whose queue is full is as unavailable as one that does not serve
		err = syscall.Sendmsg(c.fd, []byte{attachByte}, syscall.UnixRights(fds[1]), nil, msgNoSignal|syscall.MSG_DONTWAIT)
	}
	c.mu.Unlock()
	_ = syscall.Close(fds[1]) // the supervisor holds its own copy now (or nobody does)
	if err != nil {
		_ = syscall.Close(fds[0])
		if errors.Is(err, syscall.EPIPE) || errors.Is(err, syscall.ECONNRESET) {
			return nil, ErrNoChannel
		}
		return nil, fmt.Errorf("control connection: %w", err)
	}
	f := os.NewFile(uintptr(fds[0]), "control-connection")
	conn, err := net.FileConn(f)
	_ = f.Close()
	if err != nil {
		return nil, fmt.Errorf("control connection: %w", err)
	}
	return conn, nil
}

// Holds says whether the core holds id's channel. A held channel is a living supervisor's: its end closes with it, and the channel is
// dropped then.
func (r *Registry) Holds(id ID) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.byID[id] != nil
}

// Stored is one descriptor a restarted core was handed back from the fd store, with its FDNAME (the same type as
// local.Stored, which hands them over).
type Stored = struct {
	Name string
	FD   int
}

// Adopt takes the channels a restarted core was handed back from the fd store (each named sv-PID-INO; any other is
// closed). A stored channel's supervisor may be in Python or serving: it counts as serving until it says otherwise (a call
// to a supervisor in Python waits out its own deadline, as before the restart).
func (r *Registry) Adopt(stored []Stored) (adopted int) {
	for _, s := range stored {
		id, ok := parseName(s.Name)
		if !ok {
			_ = syscall.Close(s.FD)
			continue
		}
		if r.bind(id, s.FD, true, false) == nil {
			adopted++
		}
	}
	return adopted
}

func parseName(name string) (ID, bool) {
	rest, ok := strings.CutPrefix(name, namePrefix)
	if !ok {
		return ID{}, false
	}
	pidText, inoText, ok := strings.Cut(rest, "-")
	if !ok {
		return ID{}, false
	}
	pid, err := strconv.ParseInt(pidText, 10, 32)
	if err != nil || pid <= 0 {
		return ID{}, false
	}
	ino, err := strconv.ParseUint(inoText, 10, 64)
	if err != nil || ino == 0 {
		return ID{}, false
	}
	return ID{PID: int32(pid), Ino: ino}, true
}

// Len is the number of channels held (tests, status).
func (r *Registry) Len() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.byID)
}

// sdNotify sends one notification to systemd, with fd attached when fd >= 0.
func sdNotify(addr, state string, fd int) error {
	if strings.HasPrefix(addr, "@") {
		addr = "\x00" + addr[1:]
	}
	s, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("notify socket: %w", err)
	}
	defer func() { _ = syscall.Close(s) }()
	var oob []byte
	if fd >= 0 {
		oob = syscall.UnixRights(fd)
	}
	if err := syscall.Sendmsg(s, []byte(state), oob, &syscall.SockaddrUnix{Name: addr}, msgNoSignal); err != nil {
		return fmt.Errorf("notify systemd: %w", err)
	}
	return nil
}

// ReadReturns reads every channel a step has sent so far on the core's end of its return socket (it never waits) and binds
// each. A message that is not one JSON-free "pid ino" record with exactly one channel is dropped.
func (r *Registry) ReadReturns(coreEnd int) (bound int) {
	buf := make([]byte, 256)
	oob := make([]byte, syscall.CmsgSpace(4*4))
	for {
		n, oobn, flags, _, err := syscall.Recvmsg(coreEnd, buf, oob, syscall.MSG_DONTWAIT|syscall.MSG_CMSG_CLOEXEC)
		if err == syscall.EINTR {
			continue
		}
		if err != nil || n == 0 && oobn == 0 {
			return bound
		}
		var fds []int
		if msgs, perr := syscall.ParseSocketControlMessage(oob[:oobn]); perr == nil {
			for i := range msgs {
				if got, rerr := syscall.ParseUnixRights(&msgs[i]); rerr == nil {
					fds = append(fds, got...)
				}
			}
		}
		id, ok := parseReturn(buf[:n])
		if !ok || len(fds) != 1 || flags&(syscall.MSG_CTRUNC|syscall.MSG_TRUNC) != 0 {
			for _, fd := range fds {
				_ = syscall.Close(fd)
			}
			r.onError("a step returned a malformed control channel", nil)
			continue
		}
		if r.Bind(id, fds[0]) == nil {
			bound++
		}
	}
}

// parseReturn reads {"pid":N,"ino":M}, exactly as frostline_guard.return_channel writes it.
func parseReturn(b []byte) (ID, bool) {
	s := string(b)
	rest, ok := strings.CutPrefix(s, `{"pid":`)
	if !ok {
		return ID{}, false
	}
	pidText, rest, ok := strings.Cut(rest, `,"ino":`)
	if !ok {
		return ID{}, false
	}
	inoText, ok := strings.CutSuffix(rest, "}")
	if !ok {
		return ID{}, false
	}
	return parseName(namePrefix + pidText + "-" + inoText)
}
