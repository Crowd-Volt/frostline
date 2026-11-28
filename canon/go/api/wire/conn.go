package wire

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"sync"
	"syscall"
	"time"
)

// Conn carries frames over a connected unix stream socket, with descriptors attached through SCM_RIGHTS. One call per
// connection: closing the connection is a cancel (design §4).
//
// Descriptors travel with the first byte of the frame they belong to. Only a call (its declared fds, in order) and an artifact
// (exactly one) may carry them; descriptors on any other frame, a truncated control message, or a control message other than
// SCM_RIGHTS fail the connection, and every descriptor received with the failing frame is closed.
//
// On the server side every client frame also carries its sender, attached by the kernel (SO_PASSCRED, SO_PASSPIDFD):
// the process that wrote the call's bytes is the call's sender, every byte of the call must come from it, and every later
// frame must too. A connection handed to another process after it was opened cannot submit or feed a call as the opener.
type Conn struct {
	c      *net.UnixConn
	sender *Sender // the call's sender (server side, after the call frame)
	// mu guards the sender's pidfd and closed: Close cancels a call while Recv may still be comparing a frame's sender with it.
	mu     sync.Mutex
	dir    Direction
	first  bool // the next received client frame is the first
	closed bool
}

// Sender is the process that wrote a frame, from the kernel: its pid, uid and gid (SCM_CREDENTIALS) and a pidfd that
// names that process and no other (SCM_PIDFD).
type Sender struct {
	Pidfd *os.File
	PID   int32
	UID   uint32
	GID   uint32
}

// frameSender accumulates the sender of one frame's reads.
type frameSender struct {
	pidfd *os.File
	creds *Sender
	reads int
}

// NewServerConn wraps the server end: it receives client frames, the first of which must be the call. admit is the
// absolute deadline for that call frame, installed before anything is read: a peer that sends nothing, or half a frame,
// loses its connection then. The caller closes the connection on any Recv error and bounds how many connections may be
// in admission at once.
func NewServerConn(c *net.UnixConn, admit time.Time) (*Conn, error) {
	if admit.IsZero() {
		return nil, refuse("a server connection needs an admission deadline")
	}
	if err := c.SetReadDeadline(admit); err != nil {
		return nil, fmt.Errorf("wire: admission deadline: %w", err)
	}
	if err := passSender(c); err != nil {
		return nil, err
	}
	return &Conn{c: c, dir: FromClient, first: true}, nil
}

// Sender is the call's sender, known after the call frame was received. The Conn owns its pidfd.
func (c *Conn) Sender() *Sender { return c.sender }

// NewClientConn wraps the client end: it receives server frames.
func NewClientConn(c *net.UnixConn) *Conn { return &Conn{c: c, dir: FromServer} }

// Unix returns the underlying connection.
func (c *Conn) Unix() *net.UnixConn { return c.c }

// Close closes the connection (for the service that cancels the call) and the sender's pidfd.
func (c *Conn) Close() error {
	c.mu.Lock()
	c.closed = true
	if c.sender != nil && c.sender.Pidfd != nil {
		_ = c.sender.Pidfd.Close()
		c.sender.Pidfd = nil
	}
	c.mu.Unlock()
	return c.c.Close()
}

// SetReadDeadline bounds the next Recv.
func (c *Conn) SetReadDeadline(t time.Time) error { return c.c.SetReadDeadline(t) }

// SetWriteDeadline bounds the next Send.
func (c *Conn) SetWriteDeadline(t time.Time) error {
	return c.c.SetWriteDeadline(t)
}

// Send writes one frame with the given descriptors attached. The descriptors stay owned by the caller.
func (c *Conn) Send(f Frame, files ...*os.File) error {
	if err := attached(f, len(files)); err != nil {
		return err
	}
	buf, err := AppendFrame(nil, f)
	if err != nil {
		return err
	}
	var oob []byte
	if len(files) > 0 {
		fds := make([]int, len(files))
		for i, file := range files {
			fds[i] = int(file.Fd())
		}
		oob = syscall.UnixRights(fds...)
	}
	for len(buf) > 0 {
		n, _, err := c.c.WriteMsgUnix(buf, oob, nil)
		if err != nil {
			return err
		}
		buf, oob = buf[n:], nil
	}
	return nil
}

// Recv reads one frame and the descriptors attached to it. The caller owns the returned files. The length prefix is checked
// against the cap before the payload is read.
func (c *Conn) Recv() (Frame, []*os.File, error) {
	var files []*os.File
	var from frameSender
	fail := func(err error) (Frame, []*os.File, error) {
		for _, f := range files {
			_ = f.Close() // refused descriptors: nothing to report
		}
		if from.pidfd != nil {
			_ = from.pidfd.Close()
		}
		return nil, nil, err
	}
	var hdr [4]byte
	// The first byte alone: descriptors travel with it and with no later byte of the frame.
	if err := c.read(hdr[:1], &files, &from, true, true); err != nil {
		return fail(err)
	}
	if err := c.read(hdr[1:], &files, &from, false, false); err != nil {
		return fail(err)
	}
	n := binary.BigEndian.Uint32(hdr[:])
	if err := checkLength(n, c.dir, c.first); err != nil {
		return fail(err)
	}
	payload := make([]byte, n)
	if err := c.read(payload, &files, &from, false, false); err != nil {
		return fail(err)
	}
	f, err := Decode(c.dir, payload)
	if err != nil {
		return fail(err)
	}
	if err := order(f, c.dir, c.first); err != nil {
		return fail(err)
	}
	if err := attached(f, len(files)); err != nil {
		return fail(err)
	}
	if c.dir == FromClient {
		if err := c.bindSender(&from); err != nil {
			return fail(err)
		}
	}
	c.first = false
	return f, files, nil
}

// attached checks the descriptor count a frame carries: a call its declared fds, an artifact exactly one, others none.
func attached(f Frame, n int) error {
	switch v := f.(type) {
	case Call:
		if n != len(v.FDs) {
			return refuse("call declares a different number of descriptors than it attaches")
		}
	case Artifact:
		if v.Out != "" && n != 0 {
			return refuse("a parked artifact attaches no descriptor")
		}
		if v.Out == "" && n != 1 {
			return refuse("an artifact attaches exactly one descriptor")
		}
	default:
		if n != 0 {
			return refuse("descriptors attached to a frame that carries none")
		}
	}
	return nil
}

// oobSpace holds a call's descriptors and a sender's credentials and pidfd.
var oobSpace = syscall.CmsgSpace(MaxFDs*4) + syscall.CmsgSpace(12) + syscall.CmsgSpace(4)

// bindSender checks a received client frame's sender: the call frame's becomes the call's sender (its pidfd kept), and
// every later frame must come from the same process.
func (c *Conn) bindSender(from *frameSender) error {
	if from.creds == nil || from.pidfd == nil {
		return refuse("frame without its sender's credentials")
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed { // closed under this Recv: there is no call's pidfd to compare with, or to keep a new one in
		return fmt.Errorf("wire: %w", net.ErrClosed)
	}
	if c.first {
		c.sender = &Sender{Pidfd: from.pidfd, PID: from.creds.PID, UID: from.creds.UID, GID: from.creds.GID}
		from.pidfd = nil
		return nil
	}
	defer func() { _ = from.pidfd.Close(); from.pidfd = nil }()
	if c.sender == nil || *from.creds != (Sender{PID: c.sender.PID, UID: c.sender.UID, GID: c.sender.GID}) {
		return refuse("a frame from another process than the call's sender")
	}
	// The same numbers are not enough (a pid can be reused): the frame's pidfd must name the very process the call's
	// pidfd names, and that process must still be alive.
	if !sameProcess(c.sender.Pidfd, from.pidfd) {
		return refuse("a frame from another process than the call's sender")
	}
	return nil
}

func (c *Conn) read(buf []byte, files *[]*os.File, from *frameSender, header, fdsAllowed bool) error {
	got := 0
	oob := make([]byte, oobSpace)
	for got < len(buf) {
		n, oobn, flags, _, err := c.c.ReadMsgUnix(buf[got:], oob)
		if oobn > 0 || (c.dir == FromClient && n > 0) {
			before := len(*files)
			if e := collect(oob[:oobn], files, from, c.dir == FromClient); e != nil {
				return e
			}
			if !fdsAllowed && len(*files) > before {
				return refuse("descriptors attached after a frame's first byte")
			}
		}
		if flags&syscall.MSG_CTRUNC != 0 {
			return refuse("descriptor control message truncated")
		}
		if len(*files) > MaxFDs {
			return refuse("too many descriptors")
		}
		got += n
		if err != nil && errors.Is(err, io.EOF) {
			if got == 0 && header {
				return errEOF
			}
			return refuse("incomplete frame")
		}
		if err != nil {
			if errors.Is(err, os.ErrDeadlineExceeded) {
				if got == 0 && header {
					return err
				}
				return errors.Join(refuse("incomplete frame"), err)
			}
			if got == 0 && header {
				return err
			}
			return refuse("incomplete frame")
		}
		if n == 0 {
			if got == 0 && header {
				return errEOF
			}
			return refuse("incomplete frame")
		}
	}
	return nil
}

// errEOF is the clean end of a stream between frames.
var errEOF = errors.New("EOF")

// IsEOF reports whether Recv ended because the peer closed between frames.
func IsEOF(err error) bool { return errors.Is(err, errEOF) }

// collect takes every control message of one read. Descriptors go to files (the caller closes them on refusal). On the
// server side each read must carry its sender's credentials, equal across the reads of one frame; the first pidfd is kept
// and later ones are closed.
func collect(oob []byte, files *[]*os.File, from *frameSender, server bool) error {
	msgs, err := syscall.ParseSocketControlMessage(oob)
	if err != nil {
		return refuse("invalid control message")
	}
	var bad error
	creds := false
	for _, m := range msgs {
		if m.Header.Level == syscall.SOL_SOCKET && server {
			if handled, err := senderMessage(&m, from); handled {
				if err != nil {
					bad = err
				}
				if err == nil && m.Header.Type != syscall.SCM_RIGHTS {
					creds = creds || isCreds(&m)
				}
				continue
			}
		}
		if m.Header.Level != syscall.SOL_SOCKET || m.Header.Type != syscall.SCM_RIGHTS {
			bad = refuse("unexpected control message")
			continue
		}
		fds, err := syscall.ParseUnixRights(&m)
		if err != nil {
			bad = refuse("invalid descriptor message")
			continue
		}
		for _, fd := range fds {
			syscall.CloseOnExec(fd)
			*files = append(*files, os.NewFile(uintptr(fd), "wire-fd"))
		}
	}
	if server && bad == nil && !creds {
		return refuse("frame without its sender's credentials")
	}
	from.reads++
	return bad
}
