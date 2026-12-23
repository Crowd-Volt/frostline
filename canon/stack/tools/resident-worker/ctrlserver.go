package main

// The device control server: the core reaches a device only through the channel it handed this supervisor at spawn (an
// AF_UNIX SOCK_SEQPACKET socketpair end: the step that started the supervisor passed it, the core kept the other end). There
// is no listening socket and no /proc check on either side: the channel is the authentication. Each message the core sends
// on it is one byte and exactly one descriptor, a connected AF_UNIX stream socket, which this server serves as one control
// connection; anything else is dropped. MAX_CLIENTS connections; observer and tap calls hold one of MAX_WORK slots per
// device (WORK_WAIT, then a typed busy) and run under one CALL_BUDGET deadline; shutdown cancels and drains. The server tells
// the core when it serves (ctrlServing) and when it stops (ctrlStopped), so a call never waits on a supervisor in Python.

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"syscall"
	"time"
)

// Settable by tests only: the per-frame idle timeout.
var ctrlIdleTimeout = 5 * time.Second

const (
	ctrlMaxClients   = 8
	ctrlMaxWork      = 2
	ctrlWorkWait     = 3 * time.Second
	ctrlCallBudget   = 25 * time.Second
	ctrlFactsFresh   = 20 * time.Millisecond // a call that waited longer for its work slot asks for the session's record itself
	ctrlDrainTimeout = 3 * time.Second
	ctrlAttach       = 'A' // core -> supervisor: the one descriptor of this message is a new connection
	ctrlServing      = 'U' // supervisor -> core: connections attached from now on are served
	ctrlStopped      = 'D' // supervisor -> core: this server stopped (an exec back to Python); attach nothing until 'U'
)

// ctrlDispatch runs one observer or tap call: session is what the core said of the session's record with the request (nil: ask
// it); deadline covers every lock wait and mailbox search; cancelled turns true when the server stops.
type ctrlDispatch func(method string, p map[string]json.RawMessage, session map[string]any, deadline time.Time, cancelled func() bool) (map[string]any, error)

type ctrlServer struct {
	dispatch ctrlDispatch
	sample   func() (uint64, bool) // the activity count now (present_wait), or false: none
	tick     func() *tickWatch     // a watch on the file DisplayHost writes after each count bump (present_wait), or nil: poll
	channel  *net.UnixConn         // this server's own duplicate of the channel: closing it leaves the supervisor's fd open
	conns    map[net.Conn]struct{}
	work     chan struct{}
	cancel   chan struct{}
	session  string
	wg       sync.WaitGroup
	mu       sync.Mutex
	closed   bool
}

// openDirNoFollow anchors an absolute directory without following any symlink component.
func openDirNoFollow(path string) (int, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return -1, errors.New("expected an absolute directory")
	}
	fd, err := syscall.Open("/", oPath|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	for _, c := range splitPath(path) {
		next, err := syscall.Openat(fd, c, oPath|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(fd)
		if err != nil {
			return -1, err
		}
		fd = next
	}
	return fd, nil
}

func splitPath(p string) []string {
	var out []string
	for _, c := range bytes.Split([]byte(p), []byte("/")) {
		if len(c) > 0 {
			out = append(out, string(c))
		}
	}
	return out
}

func fdPath(fd int) string { return "/proc/self/fd/" + strconv.Itoa(fd) }

// startCtrlServer serves the connections the core attaches on channel (the supervisor's channel descriptor, which stays
// open and close-on-exec after close) until close.
func startCtrlServer(channel int, session string, dispatch ctrlDispatch, sample func() (uint64, bool), tick func() *tickWatch) (*ctrlServer, error) {
	// A supervisor an extension started inherits NoNewPrivs (frostline_ext.py): it may run inside a device's sandbox, and
	// never serves the core (review of #1135).
	if selfNoNewPrivs() {
		return nil, errors.New("this supervisor runs with NoNewPrivs")
	}
	if err := socketIs(channel, syscall.SOCK_SEQPACKET); err != nil {
		return nil, fmt.Errorf("control channel: %w", err)
	}
	dup, err := dupCloexec(channel)
	if err != nil {
		return nil, fmt.Errorf("control channel: %w", err)
	}
	f := os.NewFile(uintptr(dup), "control-channel")
	c, err := net.FileConn(f) // its own descriptor: f's is closed below
	_ = f.Close()
	if err != nil {
		return nil, fmt.Errorf("control channel: %w", err)
	}
	uc, ok := c.(*net.UnixConn)
	if !ok {
		_ = c.Close()
		return nil, errors.New("control channel is not a unix socket")
	}
	s := &ctrlServer{dispatch: dispatch, sample: sample, tick: tick, channel: uc, conns: map[net.Conn]struct{}{},
		work: make(chan struct{}, ctrlMaxWork), cancel: make(chan struct{}), session: session}
	if _, err := uc.Write([]byte{ctrlServing}); err != nil {
		_ = uc.Close()
		return nil, fmt.Errorf("control channel: %w", err)
	}
	s.wg.Add(1)
	go s.attach()
	return s, nil
}

// socketIs: fd is an AF_UNIX socket of type typ.
func socketIs(fd, typ int) error {
	domain, err := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, soDomain)
	if err != nil {
		return err
	}
	t, err := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_TYPE)
	if err != nil {
		return err
	}
	if domain != syscall.AF_UNIX || t != typ {
		return fmt.Errorf("descriptor %d is not an AF_UNIX socket of type %d", fd, typ)
	}
	return nil
}

const soDomain = 39 // SO_DOMAIN

func dupCloexec(fd int) (int, error) {
	r, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_DUPFD_CLOEXEC, 3)
	if e != 0 {
		return -1, e
	}
	return int(r), nil
}

// receiveAttach reads one channel message: its bytes and every descriptor it carried, received close-on-exec
// (MSG_CMSG_CLOEXEC: no fork in another goroutine can inherit one). err is final (the core's end is gone, or close).
func receiveAttach(c *net.UnixConn) (body []byte, fds []int, truncated bool, err error) {
	raw, err := c.SyscallConn()
	if err != nil {
		return nil, nil, false, err
	}
	buf := make([]byte, 16)
	oob := make([]byte, syscall.CmsgSpace(4*4)) // room for more than one: a message with two is seen whole and refused
	var n, oobn, flags int
	var rerr error
	if err := raw.Read(func(fd uintptr) bool {
		n, oobn, flags, _, rerr = syscall.Recvmsg(int(fd), buf, oob, syscall.MSG_CMSG_CLOEXEC)
		return rerr != syscall.EAGAIN
	}); err != nil {
		return nil, nil, false, err
	}
	if rerr != nil {
		return nil, nil, false, rerr
	}
	if n == 0 && oobn == 0 {
		return nil, nil, false, errors.New("the core closed the control channel")
	}
	if msgs, perr := syscall.ParseSocketControlMessage(oob[:oobn]); perr == nil {
		for i := range msgs {
			if got, rerr := syscall.ParseUnixRights(&msgs[i]); rerr == nil {
				fds = append(fds, got...)
			}
		}
	}
	return buf[:n], fds, flags&(syscall.MSG_CTRUNC|syscall.MSG_TRUNC) != 0, nil
}

// attach serves every well-formed attach message: one byte ctrlAttach and exactly one descriptor, a connected AF_UNIX
// stream socket. Any other message is dropped with every descriptor it carried.
func (s *ctrlServer) attach() {
	defer s.wg.Done()
	defer func() {
		if r := recover(); r != nil { // the device's supervisor outlives a control server fault
			logf("control channel failed: %v", r)
		}
	}()
	for {
		body, fds, truncated, err := receiveAttach(s.channel)
		if err != nil {
			return
		}
		if truncated || len(body) != 1 || body[0] != ctrlAttach || len(fds) != 1 || socketIs(fds[0], syscall.SOCK_STREAM) != nil {
			for _, fd := range fds {
				_ = syscall.Close(fd)
			}
			logf("control channel: dropped a malformed message (%d bytes, %d descriptors)", len(body), len(fds))
			continue
		}
		f := os.NewFile(uintptr(fds[0]), "control-connection")
		nc, err := net.FileConn(f)
		_ = f.Close()
		if err != nil {
			continue
		}
		c, ok := nc.(*net.UnixConn)
		if !ok {
			_ = nc.Close()
			continue
		}
		s.mu.Lock()
		if s.closed || len(s.conns) >= ctrlMaxClients {
			s.mu.Unlock()
			_ = c.Close()
			continue
		}
		s.conns[c] = struct{}{}
		s.wg.Add(1)
		s.mu.Unlock()
		go s.serve(c)
	}
}

// ctrlScanNames bounds every directory enumeration (endpoint reclaim, context rows): a directory with more entries is read
// only this far (REVIEW-1422 M5).
var ctrlScanNames = 4096

// readNamesCapped returns at most max names of dir, read in batches (never the whole directory at once).
func readNamesCapped(dir string, limit int) []string {
	f, err := os.Open(dir)
	if err != nil {
		return nil
	}
	defer func() { _ = f.Close() }()
	var out []string
	for len(out) < limit {
		batch, err := f.Readdirnames(min(256, limit-len(out)))
		out = append(out, batch...)
		if err != nil || len(batch) == 0 {
			break
		}
	}
	return out
}

func isHex(s string) bool {
	for _, c := range s {
		if (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
	}
	return true
}

const (
	oPath = 0x200000 // O_PATH on linux/arm64 and linux/amd64
)

// selfNoNewPrivs: this process carries NoNewPrivs (an extension-started supervisor inherits it on every thread).
func selfNoNewPrivs() bool {
	r, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 39, 0, 0, 0, 0, 0) // PR_GET_NO_NEW_PRIVS
	return e != 0 || r != 0
}

func (s *ctrlServer) cancelled() bool {
	select {
	case <-s.cancel:
		return true
	default:
		return false
	}
}

func (s *ctrlServer) serve(c *net.UnixConn) {
	defer s.wg.Done()
	defer func() { _ = recover() }() // one connection's fault closes that connection only
	defer func() {
		s.mu.Lock()
		delete(s.conns, c)
		s.mu.Unlock()
		_ = c.Close()
	}()
	var last int64
	for !s.cancelled() {
		body, err := readFrame(c, ctrlMaxPlanRequest, time.Now().Add(ctrlIdleTimeout))
		if err != nil {
			return
		}
		req, err := parseRequest(body)
		if err != nil || req.ID <= last || len(body) > ctrlMaxRequest && req.Method != "plan" { // ids increase (REVIEW-1422 L2)
			return
		}
		last = req.ID
		rep := s.reply(req)
		out, err := frame(rep, ctrlMaxResponse)
		if err == nil {
			if err = c.SetWriteDeadline(time.Now().Add(ctrlIdleTimeout)); err == nil {
				err = writeReply(c, out, rep.fd)
			}
		}
		if rep.fd >= 0 {
			_ = syscall.Close(rep.fd) // sent (the peer holds its own copy) or not: ours is done
		}
		if err != nil {
			return
		}
	}
}

// writeReply writes one framed reply; a descriptor goes with its first byte (SCM_RIGHTS).
func writeReply(c *net.UnixConn, out []byte, fd int) error {
	if fd >= 0 {
		n, _, err := c.WriteMsgUnix(out[:1], syscall.UnixRights(fd), nil)
		if err != nil || n != 1 {
			return errors.New("the reply's descriptor was not sent")
		}
		out = out[1:]
	}
	_, err := c.Write(out)
	return err
}

type ctrlReply struct {
	fd      int            // a descriptor sent with the reply's first byte (SCM_RIGHTS), or -1
	Result  map[string]any `json:"result,omitempty"`
	Error   *ctrlError     `json:"error,omitempty"`
	JSONRPC string         `json:"jsonrpc"`
	ID      int64          `json:"id"`
}

func (s *ctrlServer) reply(req *ctrlRequest) (out ctrlReply) {
	out = ctrlReply{JSONRPC: "2.0", ID: req.ID, fd: -1}
	defer func() {
		if r := recover(); r != nil { // an adapter error never takes the other clients down
			out.Result, out.Error = nil, cfail("internal", "device dispatcher failed", nil)
		}
		if out.Result != nil {
			if checkResult(req.Method, out.Result) != nil {
				out.Result, out.Error = nil, cfail("internal", "device reply exceeded the protocol limits", nil)
			} else if b, err := frame(out, ctrlMaxResponse); err != nil || len(b) == 0 {
				out.Result, out.Error = nil, cfail("internal", "device reply exceeded the protocol limits", nil)
			}
		}
		if out.fd >= 0 && out.Result == nil { // a refusal never carries a descriptor
			_ = syscall.Close(out.fd)
			out.fd = -1
		}
	}()
	var result map[string]any
	var err error
	deadline := time.Now().Add(callBudget(req)) // one deadline from arrival: queueing and dispatch share it (REVIEW-1422 M2)
	switch req.Method {
	case "ping":
		result = map[string]any{"session": s.session}
		if req.V >= 2 { // the request-ID log's identities, from the device (no work slot: no device I/O)
			var ids map[string]any
			if ids, err = s.dispatch("ping", nil, req.Session, deadline, s.cancelled); err == nil {
				result["v"], result["epoch"], result["generation"], result["plan"], result["facts"], result["looks"] =
					ctrlVersion, ids["epoch"], ids["generation"], ctrlPlanMethod, ctrlFacts, ctrlLooks
			}
		}
	case "seen", "tombstone": // the request-ID log: no device I/O, never queued behind taps
		result, err = s.dispatch(req.Method, req.Params, req.Session, deadline, s.cancelled)
	case "present_wait":
		after, _ := isUint(req.Params["after"])
		ms, _ := isInt(req.Params["timeout_ms"], 1, 1000)
		result = map[string]any{"count": s.presentWait(after, time.Duration(ms)*time.Millisecond)}
	default:
		arrived := time.Now()
		wait := time.NewTimer(min(ctrlWorkWait, time.Until(deadline)))
		select {
		case s.work <- struct{}{}:
			wait.Stop()
			if time.Since(arrived) > ctrlFactsFresh { // the record may have changed while the call waited: it is read again
				req.Session = nil
			}
		case <-wait.C:
			out.Error = cfail("busy", "the device is serving other control calls; nothing was sent", nil)
			return out
		case <-s.cancel:
			wait.Stop()
			out.Error = cfail("no-session", "the device control server is stopping; nothing was sent", nil)
			return out
		}
		result, err = func() (map[string]any, error) {
			defer func() { <-s.work }() // released on a dispatcher panic too (REVIEW-1422 M4)
			return s.dispatch(req.Method, req.Params, req.Session, deadline, s.cancelled)
		}()
	}
	if a, ok := result["fd"].(attachedFD); ok { // a descriptor for the reply (frame.capture), not a result field
		delete(result, "fd")
		out.fd = a.fd
	}
	var ce *ctrlError
	switch {
	case errors.As(err, &ce):
		out.Error = ce
	case err != nil:
		out.Error = cfail("internal", "device dispatcher failed", nil)
	default:
		out.Result = result
	}
	return out
}

// presentWait returns the activity count as soon as it differs from after, or nil at the timeout or shutdown. DisplayHost
// writes display.tick after every bump of the count, so with that file present the wait blocks on its inotify watch and
// reads the count once per wake (and at most every tickSafety without one: a wake is a hint, the seqlocked page is the
// answer). Without the file (an older DisplayHost, a directory switching generations) it samples every 10 ms as before.
func (s *ctrlServer) presentWait(after uint64, timeout time.Duration) any {
	end := time.Now().Add(timeout)
	var w *tickWatch
	if s.tick != nil {
		w = s.tick() // armed before the first sample: a bump after it is a queued event
		defer w.close()
	}
	for {
		if s.cancelled() {
			return nil
		}
		if s.sample != nil {
			if n, ok := s.sample(); ok && n != after && n >= 1 {
				return n
			}
		}
		left := time.Until(end)
		if left <= 0 {
			return nil
		}
		if w != nil {
			w.wait(s.cancel, min(left, tickSafety))
		} else {
			time.Sleep(min(left, 10*time.Millisecond))
		}
	}
}

// close stops attaching, tells the core (ctrlStopped), cancels calls in flight (they see cancelled() at their next lock wait
// or mailbox step) and waits for them up to ctrlDrainTimeout. The supervisor's channel descriptor stays open: only this
// server's duplicate closes.
func (s *ctrlServer) close() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	close(s.cancel)
	for c := range s.conns {
		_ = c.(*net.UnixConn).CloseRead() //nolint:forcetypeassert // every conn comes from the server's UnixListener
	}
	s.mu.Unlock()
	_ = s.channel.SetWriteDeadline(time.Now().Add(time.Second))
	_, _ = s.channel.Write([]byte{ctrlStopped})
	_ = s.channel.SetReadDeadline(time.Now()) // ends attach's read; Close of the duplicate alone would not
	done := make(chan struct{})
	go func() { s.wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(ctrlDrainTimeout):
		// past the drain: close every connection both ways, so a worker blocked writing to a slow reader ends now
		// (REVIEW-1422 M5), and give the workers a moment to return
		s.mu.Lock()
		for c := range s.conns {
			_ = c.Close()
		}
		s.mu.Unlock()
		select {
		case <-done:
		case <-time.After(time.Second):
		}
	}
	_ = s.channel.Close()
}
