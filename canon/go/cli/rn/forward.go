package rn

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"sync"
	"syscall"
	"time"

	"frostline/cli/lforward"
)

const (
	maxOpen   = 128
	queueCap  = 64 * 1024 * 1024
	openRate  = 50
	openBurst = 100
	pingEvery = 15 * time.Second
	helloWait = 25 * time.Second
)

// Forward carries one device-scoped forward: into the Metro front through socket pairs, or (a backend) to the same port on
// this machine's loopback. The box end is `forward agent`, run through this front; its frames travel on its standard streams.
type Forward struct {
	process  *exec.Cmd
	stdin    io.WriteCloser
	mux      *lforward.Mux
	budget   *lforward.Budget
	stderr   io.Writer
	handler  func(net.Conn)
	hello    chan Answer
	closed   chan struct{}
	waited   chan struct{}
	pipes    map[uint32]*lforward.Pipe
	dialing  map[uint32]bool
	id       string
	port     int
	mu       sync.Mutex
	once     sync.Once
	backend  bool
	ended    bool
	helloSet bool
}

// StartForward starts `forward agent` for PORT. A backend forward dials 127.0.0.1:PORT for each device connection; the
// Metro forward gives each connection to handler.
func StartForward(ctx context.Context, cli CLI, port int, stderr io.Writer, backend bool, handler func(net.Conn)) (*Forward, error) {
	f := &Forward{
		id: fmt.Sprintf("rn-%d", port), port: port, backend: backend, handler: handler, stderr: stderr,
		budget: lforward.NewBudget(queueCap, openRate, openBurst),
		hello:  make(chan Answer, 1), closed: make(chan struct{}), waited: make(chan struct{}),
		pipes: map[uint32]*lforward.Pipe{}, dialing: map[uint32]bool{},
	}
	f.process = cli.Command(ctx, "forward", "agent", "--id", f.id, "--port", fmt.Sprint(port))
	f.process.Cancel = func() error { return nil } // the forward ends by its input closing, in Close
	f.process.Stderr = stderr
	in, err := f.process.StdinPipe()
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	out, err := f.process.StdoutPipe()
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	if err = f.process.Start(); err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	f.stdin, f.mux = in, lforward.NewMux(out, in)
	go func() { _ = f.process.Wait(); close(f.waited) }()
	go f.receive(ctx)
	go f.ping()
	return f, nil
}

// Hello is the box's answer to the start: the address and whether the forward is armed.
func (f *Forward) Hello() <-chan Answer { return f.hello }

// Closed is closed when the forward has ended.
func (f *Forward) Closed() <-chan struct{} { return f.closed }

func (f *Forward) ping() {
	ticker := time.NewTicker(pingEvery)
	defer ticker.Stop()
	for {
		select {
		case <-f.closed:
			return
		case <-ticker.C:
			if f.mux.Send(lforward.FramePing, 0, nil) != nil {
				return
			}
		}
	}
}

func (f *Forward) setHello(value map[string]any) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if !f.helloSet {
		f.helloSet = true
		f.hello <- value
	}
}

func (f *Forward) done(pipe *lforward.Pipe) {
	f.mu.Lock()
	delete(f.pipes, pipe.ID)
	f.mu.Unlock()
}

func (f *Forward) open(ctx context.Context, cid uint32, request []byte) {
	var req struct {
		ID string `json:"id"`
	}
	f.mu.Lock()
	_, taken := f.pipes[cid]
	allowed := json.Unmarshal(request, &req) == nil && req.ID == f.id && !taken && !f.dialing[cid] &&
		len(f.pipes)+len(f.dialing) < maxOpen && f.budget.MayOpen() && !f.ended
	if allowed {
		f.dialing[cid] = true
	}
	f.mu.Unlock()
	switch {
	case !allowed:
		_ = f.mux.Send(lforward.FrameFail, cid, []byte("forward connection refused"))
	case f.backend: // a slow connect must not stall the frames of the other connections
		go f.connect(ctx, cid)
	default:
		channel, front, err := socketPair()
		if err != nil {
			f.drop(cid)
			_ = f.mux.Send(lforward.FrameFail, cid, []byte("forward connection refused"))
			return
		}
		if f.carry(cid, channel) {
			go f.handler(front)
		} else {
			_ = front.Close()
		}
	}
}

func (f *Forward) drop(cid uint32) {
	f.mu.Lock()
	delete(f.dialing, cid)
	f.mu.Unlock()
}

func (f *Forward) connect(ctx context.Context, cid uint32) {
	channel, err := backendConnect(ctx, f.port, 10*time.Second)
	if err != nil {
		f.drop(cid)
		_, _ = fmt.Fprintf(f.stderr, "port %d: %v\n", f.port, err)
		text := err.Error()
		if len(text) > 200 {
			text = text[:200]
		}
		_ = f.mux.Send(lforward.FrameFail, cid, []byte(text))
		return
	}
	if !f.carry(cid, channel) {
		_ = channel.Close()
	}
}

// carry starts the pipe for a dialled connection; false when the forward ended meanwhile.
func (f *Forward) carry(cid uint32, channel net.Conn) bool {
	f.mu.Lock()
	delete(f.dialing, cid)
	if f.ended {
		f.mu.Unlock()
		return false
	}
	pipe := lforward.NewPipe(f.mux, cid, channel, f.budget, f.done)
	f.pipes[cid] = pipe
	f.mu.Unlock()
	if f.mux.Send(lforward.FrameOpened, cid, nil) != nil {
		return false
	}
	pipe.Start()
	return true
}

func (f *Forward) receive(ctx context.Context) {
	acknowledged := false
	defer func() {
		if !acknowledged {
			f.setHello(map[string]any{"ok": false, "message": "the device forward closed before startup"})
		}
		f.mu.Lock()
		f.ended = true
		remaining := make([]*lforward.Pipe, 0, len(f.pipes))
		for _, pipe := range f.pipes {
			remaining = append(remaining, pipe)
		}
		f.mu.Unlock()
		for _, pipe := range remaining {
			pipe.Close()
		}
		f.once.Do(func() { close(f.closed) })
	}()
	for {
		frame, err := f.mux.Recv()
		if err != nil {
			return
		}
		switch frame.Type {
		case lforward.FrameHello:
			if !acknowledged {
				f.setHello(decodeObject(frame.Payload))
				acknowledged = true
			}
		case lforward.FrameBye:
			if !acknowledged {
				f.setHello(decodeObject(frame.Payload))
				acknowledged = true
			}
			return
		case lforward.FrameOpen:
			if acknowledged {
				f.open(ctx, frame.Conn, frame.Payload)
			}
		case lforward.FrameData, lforward.FrameEOF, lforward.FrameClose:
			if !acknowledged {
				continue
			}
			f.mu.Lock()
			pipe := f.pipes[frame.Conn]
			f.mu.Unlock()
			switch {
			case pipe == nil:
			case frame.Type == lforward.FrameClose:
				pipe.Close()
			default:
				pipe.Feed(frame.Payload, frame.Type == lforward.FrameEOF)
			}
		}
	}
}

func decodeObject(data []byte) map[string]any {
	out := map[string]any{}
	if json.Unmarshal(data, &out) != nil {
		return map[string]any{"ok": false, "message": "the device forward sent an unreadable start"}
	}
	return out
}

// Close ends the forward: its input closes first so the agent leaves cleanly, then it is stopped.
func (f *Forward) Close() {
	_ = f.stdin.Close()
	select {
	case <-f.waited:
	case <-time.After(8 * time.Second):
		_ = f.process.Process.Signal(syscall.SIGTERM)
		select {
		case <-f.waited:
		case <-time.After(4 * time.Second):
			_ = f.process.Process.Kill()
			<-f.waited
		}
	}
}

// socketPair is a connected pair of stream sockets: the carried connection and the end the Metro front serves.
func socketPair() (net.Conn, net.Conn, error) {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err != nil {
		return nil, nil, fmt.Errorf("rn: %w", err)
	}
	conns := make([]net.Conn, 2)
	for i, fd := range fds {
		syscall.CloseOnExec(fd)
		file := os.NewFile(uintptr(fd), "rn-pair") // #nosec G115 -- a descriptor number
		conn, ferr := net.FileConn(file)
		_ = file.Close()
		if ferr != nil {
			for _, c := range conns[:i] {
				_ = c.Close()
			}
			return nil, nil, fmt.Errorf("rn: %w", ferr)
		}
		conns[i] = conn
	}
	return conns[0], conns[1], nil
}

var errBackendOwner = errors.New("the listener belongs to another Unix account")

// backendConnect dials the caller's backend on loopback. On Linux the listener must be this account's or root's, so a
// process another unprivileged account put on the port never receives the app's requests; backendOwnerAllowed says why
// root's is accepted and what that does not cover.
func backendConnect(ctx context.Context, port int, timeout time.Duration) (net.Conn, error) {
	conn, err := dialTimeout(ctx, "tcp", net.JoinHostPort("127.0.0.1", fmt.Sprint(port)), timeout)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	if err = checkListenerOwner(conn, port); err != nil {
		_ = conn.Close()
		return nil, err
	}
	if tcp, ok := conn.(*net.TCPConn); ok {
		_ = tcp.SetNoDelay(true)
	}
	return conn, nil
}

// dialTimeout dials with a time limit and no other context.
func dialTimeout(ctx context.Context, network, address string, timeout time.Duration) (net.Conn, error) {
	dialer := net.Dialer{Timeout: timeout}
	conn, err := dialer.DialContext(ctx, network, address)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	return conn, nil
}
