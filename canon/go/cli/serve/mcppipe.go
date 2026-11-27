//go:build linux

package serve

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/codemode"
	"frostline/cli/session"
)

const (
	pipeCallHead = 10 * time.Second
	pipeGrace    = 5 * time.Second
	pipeIdle     = 30 * time.Minute
	pipePerToken = 4
	pipeMember   = 8
	pipeChunk    = 256 << 10
	// pipeStdinCap bounds the input held for a session that is busy with a tool call. It is twice the longest MCP line, so a
	// client that waits for its answers never reaches it.
	pipeStdinCap = 32 << 20
	// pipeReportLine bounds one line of the front's tool audit.
	pipeReportLine = 4 << 10
	// pipeDrain is how long a read of the front's output or audit may wait once the session's processes are gone: only
	// a process serve did not stop can still hold them open.
	pipeDrain = time.Second
)

// A session's front takes these from serve's environment and nothing else: any other variable could change whose call a
// tool call is, where it goes, how restricted it is, or what the launched app receives.
var (
	pipeKeeps        = []string{"PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "FROSTLINE_HOME", "FROSTLINE_STATE", "FROSTLINE_CONFIG", "FROSTLINE_WRAPPER", "FROSTLINE_JOURNAL"} //nolint:gochecknoglobals // a constant list
	pipeKeepPrefixes = []string{"LC_", "XDG_"}                                                                                                                                                            //nolint:gochecknoglobals // a constant list
)

var (
	pipeReportDevice  = regexp.MustCompile(`^(?:[0-9A-Za-z][0-9A-Za-z-]{0,15})?$`)           //nolint:gochecknoglobals // a compiled constant
	pipeReportOutcome = regexp.MustCompile(`^(?:start|ok|error:[a-z][a-z-]{0,31}|invalid)$`) //nolint:gochecknoglobals // a compiled constant
)

// errNoAuditor: the audit of each tool call is a security control, so a pipe wired without it opens nothing.
var errNoAuditor = errors.New("serve: the mcp pipe has no auditor, so it opens no session")

// MCPPipe is the box end of a laptop's `frostline mcp`: the https.Pipe for the verb mcp. It runs one `frostline mcp` as
// the serving member and carries its standard streams over the call, so the transport's authentication, policy,
// revocation and audit apply to the session as to any call, and it audits each tool call the front reports. The policy
// admits only an admin token with no device pin: nothing between the two ends reads the MCP messages.
//
// A client that ends its input ends the session normally. A connection that closes first (a dropped client, a revoke,
// serve stopping), a session idle for Idle, or one with too much input queued is cut: its queued input is dropped and its
// input closed. Either way every process the session started, the front and its tool calls, then gets SIGTERM, and
// SIGKILL if it is still there after Grace. Only a session keeper, which takes the device down later, stays.
type MCPPipe struct {
	Log      *slog.Logger  // nil discards
	Audit    https.Auditor // required: Open refuses without it, so that no session runs unaudited
	open     map[https.TokenName]int
	Front    string        // the front binary to run
	Dir      string        // each session works in a new private folder under it ("" is the system's temporary folder)
	Env      []string      // serve's environment
	Grace    time.Duration // default 5 s
	Idle     time.Duration // a session with no input and no tool call running for this long ends (default 30 min)
	PerToken int           // open sessions of one token (default 4)
	Member   int           // open sessions of all tokens (default 8)
	stdinCap int           // queued input over this ends a session (pipeStdinCap; tests set less)
	total    int
	live     sync.WaitGroup
	mu       sync.Mutex
}

// Wait blocks until every session has ended. Call it after the server has closed its streams.
func (p *MCPPipe) Wait() { p.live.Wait() }

// Open returns the transport's end of a new session for grant, which counts against grant's limit until every process of
// the session is gone. The session ends when that connection closes, which the transport does when ctx ends.
func (p *MCPPipe) Open(ctx context.Context, grant https.Grant) (*wire.Conn, error) {
	if p.Audit == nil {
		return nil, errNoAuditor
	}
	if err := p.acquire(grant.Name); err != nil {
		return nil, err
	}
	near, inner, err := pipeConns()
	if err != nil {
		p.release(grant.Name)
		return nil, err
	}
	keep := context.WithoutCancel(ctx) // a cancelled context must not kill the front: reap ends it in steps
	p.live.Go(func() {
		defer p.release(grant.Name)
		p.serve(keep, grant.Name, inner)
	})
	return near, nil
}

func (p *MCPPipe) acquire(name https.TokenName) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	perToken, member := orDefault(p.PerToken, pipePerToken), orDefault(p.Member, pipeMember)
	switch {
	case p.open[name] >= perToken:
		return fmt.Errorf("%w: this token has %d MCP sessions open, its limit; end one first", https.ErrPipeBusy, perToken)
	case p.total >= member:
		return fmt.Errorf("%w: this account has %d MCP sessions open, its limit; end one first", https.ErrPipeBusy, member)
	}
	if p.open == nil {
		p.open = map[https.TokenName]int{}
	}
	p.open[name]++
	p.total++
	return nil
}

func (p *MCPPipe) release(name https.TokenName) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.open[name]--; p.open[name] == 0 {
		delete(p.open, name)
	}
	p.total--
}

func orDefault[T int | time.Duration](value, fallback T) T {
	if value <= 0 {
		return fallback
	}
	return value
}

// pipeConns returns the two ends of a session's connection: the transport's and the session's.
func pipeConns() (near, far *wire.Conn, err error) {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, nil, fmt.Errorf("serve: mcp pipe: %w", err)
	}
	client, clientErr := unixConn(fds[0])
	server, serverErr := unixConn(fds[1])
	if err = errors.Join(clientErr, serverErr); err == nil {
		// Before the call is sent: the receiving end must ask the kernel for the sender first.
		if far, err = wire.NewServerConn(server, time.Now().Add(pipeCallHead)); err == nil {
			return wire.NewClientConn(client), far, nil
		}
	}
	for _, c := range []*net.UnixConn{client, server} {
		if c != nil {
			_ = c.Close()
		}
	}
	return nil, nil, fmt.Errorf("serve: mcp pipe: %w", err)
}

func unixConn(fd int) (*net.UnixConn, error) {
	f := os.NewFile(uintptr(fd), "mcp-pipe")
	defer func() { _ = f.Close() }() // FileConn holds its own duplicate
	c, err := net.FileConn(f)
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	u, ok := c.(*net.UnixConn)
	if !ok {
		_ = c.Close()
		return nil, errors.New("serve: not a unix socket")
	}
	return u, nil
}

// pipeArgv is the front's argv for a session: the call's device, then the options of `frostline mcp` the laptop sent,
// each checked and passed as one word.
func pipeArgv(call *wire.Call) ([]string, error) {
	var options struct {
		Grace   *int   `json:"grace"`
		Session string `json:"session"`
		Keep    bool   `json:"keep"`
	}
	decoder := json.NewDecoder(strings.NewReader(string(call.Args)))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&options); err != nil {
		return nil, fmt.Errorf("unknown mcp options: %w", err)
	}
	if len(call.FDs) > 0 {
		return nil, errors.New("mcp takes no files")
	}
	var argv []string
	if call.Device != "" {
		argv = append(argv, "--device="+string(call.Device))
	}
	argv = append(argv, "mcp", "--client-files") // execute's file is read on the agent's machine, never here
	if options.Session != "" {
		if !session.Valid(options.Session) {
			return nil, errors.New("invalid session id")
		}
		argv = append(argv, "--session="+options.Session)
	}
	if options.Keep {
		argv = append(argv, "--keep")
	}
	if options.Grace != nil {
		argv = append(argv, "--grace="+strconv.Itoa(*options.Grace))
	}
	return argv, nil
}

// pipeEnv is the front's environment: what it keeps of serve's, the pipe's id and the descriptor of its tool audit.
func pipeEnv(base []string, id string) []string {
	kept := slices.DeleteFunc(slices.Clone(base), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return !slices.Contains(pipeKeeps, name) &&
			!slices.ContainsFunc(pipeKeepPrefixes, func(prefix string) bool { return strings.HasPrefix(name, prefix) })
	})
	return append(kept, session.PipeEnv+"="+id, session.PipeAuditEnv+"=3") // 3: the first of exec's ExtraFiles
}

// afterEnd reads a stream the session's processes write. It is read to its end however long its bytes take to be
// carried on (exec's own copy closes the pipe a fixed time after the front exits, dropping what a slow transport had not
// sent). Once ended is closed, each read waits at most pipeDrain for more.
type afterEnd struct {
	f     *os.File
	ended <-chan struct{}
}

func (s afterEnd) Read(b []byte) (int, error) {
	select {
	case <-s.ended:
		_ = s.f.SetReadDeadline(time.Now().Add(pipeDrain))
	default:
	}
	return s.f.Read(b) //nolint:wrapcheck // io.EOF is matched by the copier
}

// pipeOut sends one of the front's output streams as frames. The two streams share the connection's lock.
type pipeOut struct {
	conn  *wire.Conn
	mu    *sync.Mutex
	frame func([]byte) wire.Frame
}

func (o pipeOut) Write(b []byte) (int, error) {
	for sent := 0; sent < len(b); {
		n := min(len(b)-sent, pipeChunk)
		if err := o.send(o.frame(b[sent : sent+n])); err != nil {
			return sent, err
		}
		sent += n
	}
	return len(b), nil
}

func (o pipeOut) send(f wire.Frame) error {
	o.mu.Lock()
	defer o.mu.Unlock()
	if err := o.conn.Send(f); err != nil {
		return fmt.Errorf("serve: mcp pipe: %w", err)
	}
	return nil
}

// say tells the client why the session is ending. It fails silently when nobody is there.
func (o pipeOut) say(message string) { _, _ = o.Write([]byte("frostline mcp: " + message + "\n")) }

// pipeIn queues the client's input for the front, so that the connection is still read (and a close still seen) while the
// front is busy and not reading.
type pipeIn struct {
	cond   *sync.Cond
	chunks [][]byte
	limit  int
	held   int
	mu     sync.Mutex
	closed bool
}

func newPipeIn(limit int) *pipeIn {
	q := &pipeIn{limit: limit}
	q.cond = sync.NewCond(&q.mu)
	return q
}

// push queues b and reports false when the queue is full. A closed queue takes and drops it.
func (q *pipeIn) push(b []byte) bool {
	q.mu.Lock()
	defer q.mu.Unlock()
	if q.closed || q.held+len(b) > q.limit {
		return q.closed
	}
	q.chunks, q.held = append(q.chunks, b), q.held+len(b)
	q.cond.Broadcast()
	return true
}

// pushWait queues b, waiting while the queue is full, and reports false once the queue is closed: the reader of a call is held
// back instead of the queue growing.
func (q *pipeIn) pushWait(b []byte) bool {
	q.mu.Lock()
	defer q.mu.Unlock()
	for !q.closed && q.held > 0 && q.held+len(b) > q.limit {
		q.cond.Wait()
	}
	if q.closed {
		return false
	}
	q.chunks, q.held = append(q.chunks, b), q.held+len(b)
	q.cond.Broadcast()
	return true
}

func (q *pipeIn) close() {
	q.mu.Lock()
	defer q.mu.Unlock()
	q.closed = true
	q.cond.Broadcast()
}

// discard closes the queue and drops what it holds: a cut session starts nothing more.
func (q *pipeIn) discard() {
	q.mu.Lock()
	defer q.mu.Unlock()
	q.closed, q.chunks, q.held = true, nil, 0
	q.cond.Broadcast()
}

// drain writes the queue into w until the queue is closed and empty, then closes w.
func (q *pipeIn) drain(w io.WriteCloser) {
	defer func() { _ = w.Close() }()
	for {
		q.mu.Lock()
		for len(q.chunks) == 0 && !q.closed {
			q.cond.Wait()
		}
		if len(q.chunks) == 0 {
			q.mu.Unlock()
			return
		}
		chunk := q.chunks[0]
		q.chunks, q.held = q.chunks[1:], q.held-len(chunk)
		q.cond.Broadcast() // a push that was waiting for room
		q.mu.Unlock()
		if _, err := w.Write(chunk); err != nil {
			q.close()
			return // the front stopped reading: it is ending
		}
	}
}

// drainTo writes the queue into w until the queue is closed and empty, then runs after (the end of the input).
func (q *pipeIn) drainTo(w io.Writer, after func()) {
	defer after()
	for {
		q.mu.Lock()
		for len(q.chunks) == 0 && !q.closed {
			q.cond.Wait()
		}
		if len(q.chunks) == 0 {
			q.mu.Unlock()
			return
		}
		chunk := q.chunks[0]
		q.chunks, q.held = q.chunks[1:], q.held-len(chunk)
		q.cond.Broadcast()
		q.mu.Unlock()
		if _, err := w.Write(chunk); err != nil {
			q.discard()
			return
		}
	}
}

// activity is when a session last did something, and how many tool calls it is running.
type activity struct {
	last    time.Time
	running int
	mu      sync.Mutex
}

func (a *activity) note(calls int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.running = max(a.running+calls, 0)
	a.last = time.Now()
}

// idle is how long nothing has happened; zero while a tool call runs.
func (a *activity) idle() time.Duration {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.running > 0 {
		return 0
	}
	return time.Since(a.last)
}

// watch calls expire once the session has been idle for limit, unless done closes first.
func (a *activity) watch(done <-chan struct{}, limit time.Duration, expire func()) {
	timer := time.NewTimer(limit)
	defer timer.Stop()
	for {
		select {
		case <-done:
			return
		case <-timer.C:
		}
		idle := a.idle()
		if idle >= limit {
			expire()
			return
		}
		timer.Reset(limit - idle)
	}
}

func (p *MCPPipe) serve(ctx context.Context, token https.TokenName, conn *wire.Conn) {
	var reading sync.WaitGroup
	defer reading.Wait()
	defer func() { _ = conn.Close() }()
	first, files, err := conn.Recv()
	for _, f := range files {
		_ = f.Close()
	}
	call, ok := first.(wire.Call)
	if err != nil || !ok || conn.SetReadDeadline(time.Time{}) != nil {
		p.warn(ctx, "mcp pipe: no call frame", err)
		return
	}
	var mu sync.Mutex
	stdout := pipeOut{conn: conn, mu: &mu, frame: func(b []byte) wire.Frame { return wire.Out{B64: b} }}
	stderr := pipeOut{conn: conn, mu: &mu, frame: func(b []byte) wire.Frame { return wire.Err{B64: b} }}
	refuse := func(message string, code int) {
		stderr.say(message)
		_ = stdout.send(wire.Exit{Code: code})
	}
	if stdout.send(wire.Accepted{Call: call.ID}) != nil {
		return
	}
	argv, err := pipeArgv(&call)
	if err != nil {
		refuse(err.Error(), 2)
		return
	}
	failed := func(err error) {
		p.warn(ctx, "mcp pipe: start", err)
		refuse("the box could not start the MCP server", 1)
	}
	dir, err := os.MkdirTemp(p.Dir, "mcp-pipe-*")
	if err != nil {
		failed(err)
		return
	}
	defer func() { _ = os.RemoveAll(dir) }()
	var streams [3]struct{ read, write *os.File } // the front's stdout, stderr and tool audit
	defer func() {
		for _, s := range streams {
			for _, f := range []*os.File{s.read, s.write} {
				if f != nil {
					_ = f.Close() // a second close of a writing end only reports that it was closed
				}
			}
		}
	}()
	for i := range streams {
		if streams[i].read, streams[i].write, err = os.Pipe(); err != nil {
			failed(err)
			return
		}
	}
	id := rand.Text()
	// The session ends with its connection, in steps (reap), never at once with a context.
	command := exec.CommandContext(ctx, p.Front, argv...) // #nosec G204 -- the box's own front with checked words
	command.Dir = dir
	command.Env = pipeEnv(p.Env, id)
	command.Stdout, command.Stderr = streams[0].write, streams[1].write
	command.ExtraFiles = []*os.File{streams[2].write}
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	input, err := command.StdinPipe()
	if err == nil {
		err = command.Start()
	}
	for _, s := range streams {
		_ = s.write.Close() // the front holds the only writing ends
	}
	if err != nil {
		failed(err)
		return
	}
	queue := newPipeIn(orDefault(p.stdinCap, pipeStdinCap))
	busy := &activity{last: time.Now()}
	end := sync.OnceFunc(func() {
		queue.discard()
		if left := reap(id, orDefault(p.Grace, pipeGrace)); left > 0 {
			p.warn(ctx, "mcp pipe: processes outlived SIGKILL", fmt.Errorf("%d of session %s", left, id))
		}
	})
	var exited, cut atomic.Bool // the front has ended; serve cut the session while it had not
	cutShort := func() {
		if !exited.Load() {
			cut.Store(true) // before any signal: every report a signal causes is read after this
		}
		end()
	}
	ended := make(chan struct{}) // the session's processes are gone
	var carried sync.WaitGroup
	for i, to := range []pipeOut{stdout, stderr} {
		from := streams[i].read
		carried.Go(func() {
			if _, cerr := io.Copy(to, afterEnd{from, ended}); cerr != nil {
				_ = from.Close() // nobody takes it any more: the front's next write fails instead of blocking
			}
		})
	}
	carried.Go(func() { p.auditCalls(afterEnd{streams[2].read, ended}, token, busy, &cut) })
	done := make(chan struct{})
	reading.Go(func() { queue.drain(input) })
	reading.Go(func() { pumpSession(conn, queue, busy, stderr, &reading, cutShort) })
	reading.Go(func() {
		idle := orDefault(p.Idle, pipeIdle)
		busy.watch(done, idle, func() {
			stderr.say(fmt.Sprintf("session closed after %s idle", idle))
			cutShort()
		})
	})
	waitErr := command.Wait()
	exited.Store(true)
	close(done)
	queue.close()
	end() // whatever the session left running, however it ended
	close(ended)
	for _, s := range streams {
		_ = s.read.SetReadDeadline(time.Now().Add(pipeDrain)) // wakes a read that is already waiting
	}
	carried.Wait()
	code := command.ProcessState.ExitCode()
	if code < 0 {
		code = 1
	}
	var exit *exec.ExitError
	if waitErr != nil && !errors.As(waitErr, &exit) {
		p.warn(ctx, "mcp pipe: wait", waitErr)
	}
	_ = stdout.send(wire.Exit{Code: code}) // fails when the connection was cut: nobody is there
}

// pumpSession reads the client's frames until the connection closes. Any end but a session that already finished cuts it.
func pumpSession(conn *wire.Conn, queue *pipeIn, busy *activity, stderr pipeOut, ending *sync.WaitGroup, end func()) {
	defer end()
	full := false
	for {
		frame, files, err := conn.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			return
		}
		switch v := frame.(type) {
		case wire.Stdin:
			busy.note(0)
			if !full && !queue.push(v.B64) {
				full = true
				stderr.say(fmt.Sprintf("more than %d MiB of input queued while a tool call ran; session ended", queue.limit>>20))
				// Keep reading until the connection closes: a transport that cannot send would drop the reason and exit.
				ending.Go(end)
			}
		case wire.StdinEOF:
			queue.close()
		default:
			return // cancel, or a frame a client never sends here
		}
	}
}

// auditCalls records each tool call the front reports, as it starts and as it ends. Every word is checked again here:
// the log gets a tool and a device name and an outcome class, never text a caller chose. A call the session ended under
// gets its end line here (the front answers one call at a time). Once cut is set, a call that did not end well is logged
// as cut: serve's signals stop it, and the front may report that as a timeout or any other failure.
func (p *MCPPipe) auditCalls(reports io.Reader, token https.TokenName, busy *activity, cut *atomic.Bool) {
	var open *session.ToolReport
	var began time.Time
	record := func(call session.ToolReport) {
		p.Audit.Record(&https.Event{At: time.Now(), Token: token, Route: "mcp", Verb: wire.VerbName("mcp:" + call.Tool),
			Device: wire.DeviceID(call.Device), Outcome: call.Outcome, Elapsed: time.Duration(max(call.MS, 0)) * time.Millisecond})
	}
	lines := bufio.NewScanner(reports)
	lines.Buffer(make([]byte, pipeReportLine), pipeReportLine)
	for lines.Scan() {
		var call session.ToolReport
		if json.Unmarshal(lines.Bytes(), &call) != nil {
			continue
		}
		if call.Tool != codemode.ToolExecute && call.Tool != codemode.ToolSearch {
			call.Tool = "unknown"
		}
		if !pipeReportDevice.MatchString(call.Device) {
			call.Device = "invalid"
		}
		if !pipeReportOutcome.MatchString(call.Outcome) {
			call.Outcome = "invalid"
		}
		if call.Outcome == session.ToolStarted {
			started := call
			open, began = &started, time.Now()
			busy.note(1)
		} else {
			open = nil
			busy.note(-1)
			if call.Outcome != session.ToolOK && cut.Load() {
				call.Outcome = session.ToolCut
			}
		}
		record(call)
	}
	_, _ = io.Copy(io.Discard, reports) // an unreadable line must not leave the front blocked on a full pipe
	if open != nil {
		open.Outcome, open.MS = session.ToolFailed+"session-ended", time.Since(began).Milliseconds()
		if cut.Load() {
			open.Outcome = session.ToolCut
		}
		record(*open)
	}
}

func (p *MCPPipe) warn(ctx context.Context, message string, err error) {
	if p.Log != nil {
		p.Log.WarnContext(ctx, message, "err", err)
	}
}
