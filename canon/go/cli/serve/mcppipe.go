//go:build linux

package serve

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/codemode"
	"frostline/domain/lazyre"
	"frostline/session"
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
	pipeReportDevice  = lazyre.New(`^(?:[0-9A-Za-z][0-9A-Za-z-]{0,15})?$`)           //nolint:gochecknoglobals // a compiled constant
	pipeReportOutcome = lazyre.New(`^(?:start|ok|error:[a-z][a-z-]{0,31}|invalid)$`) //nolint:gochecknoglobals // a compiled constant
)

// errNoAuditor: the audit of each tool call is a security control, so a pipe wired without it opens nothing.
var errNoAuditor = errors.New("serve: the mcp pipe has no auditor, so it opens no session")

// MCPPipe is the box end of a laptop's `frostline mcp`: the https.Pipe for the verb mcp. Serve execs nothing, so the session
// runs in the member's MCP broker (frostline-mcp-broker.service, MCPBroker), which serve asks over a unix socket for one
// `frostline mcp` and whose standard streams it carries over the call. The transport's authentication, policy, revocation
// and audit apply to the session as to any call, and serve audits each tool call the front reports. The policy admits a token
// with the drive scope; the session's tool calls hold exactly that token's scopes and device pin (MCPAuthority), because
// nothing between the two ends reads the MCP messages.
//
// A client that ends its input ends the session normally. A connection that closes first (a dropped client, a revoke,
// serve stopping), a session idle for Idle, or one with too much input queued is cut: its queued input is dropped, the broker
// is told, and every process the session started, the front and its tool calls, gets SIGTERM, and SIGKILL if it is still there
// after the broker's grace. Only a session keeper, which takes the device down later, stays.
type MCPPipe struct {
	Log      *slog.Logger  // nil discards
	Audit    https.Auditor // required: Open refuses without it, so that no session runs unaudited
	open     map[https.TokenName]int
	Socket   string        // the member's MCP broker socket (MCPSocket(RuntimeDir()) when empty)
	Grace    time.Duration // the broker's grace, which serve waits out after a cut (default 5 s)
	Idle     time.Duration // a session with no input and no tool call running for this long ends (default 30 min)
	PerToken int           // open sessions of one token (default 4)
	MemberN  int           // open sessions of all tokens (default 8)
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
		p.serve(keep, grant, inner)
	})
	return near, nil
}

func (p *MCPPipe) acquire(name https.TokenName) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	perToken, member := orDefault(p.PerToken, pipePerToken), orDefault(p.MemberN, pipeMember)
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

func (p *MCPPipe) serve(ctx context.Context, grant https.Grant, conn *wire.Conn) {
	token := grant.Name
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
	authority, err := pipeAuthority(grant)
	if err != nil {
		refuse(err.Error(), 2)
		return
	}
	failed := func(err error) {
		p.warn(ctx, "mcp pipe: start", err)
		refuse("the box could not start the MCP server (its MCP broker is not answering)", 1)
	}
	dialer := net.Dialer{Timeout: 10 * time.Second}
	broker, err := dialer.DialContext(ctx, "unix", orDefaultString(p.Socket, MCPSocket(RuntimeDir())))
	if err != nil {
		failed(err)
		return
	}
	defer func() { _ = broker.Close() }()
	link := &brokerLink{conn: broker}
	request, _ := json.Marshal(mcpRequest{Argv: argv, Name: authority.Name, Hash: authority.Hash, Scopes: authority.Scopes, Devices: authority.Devices})
	if _, err = broker.Write(append(request, '\n')); err != nil {
		failed(err)
		return
	}
	queue := newPipeIn(orDefault(p.stdinCap, pipeStdinCap))
	busy := &activity{last: time.Now()}
	var exited, cut atomic.Bool // the front has ended; serve cut the session while it had not
	var cutter *time.Timer
	var cutMu sync.Mutex
	var cutOnce sync.Once
	end := func() { // serve's whole part in ending a session: tell the broker, which stops every process of it, and give it time
		cutOnce.Do(func() {
			queue.discard()
			_ = link.send('k', nil)
			cutMu.Lock()
			cutter = time.AfterFunc(orDefault(p.Grace, pipeGrace)+reapAfterKill+2*pipeDrain, func() { _ = broker.Close() })
			cutMu.Unlock()
		})
	}
	defer func() {
		cutMu.Lock()
		defer cutMu.Unlock()
		if cutter != nil {
			cutter.Stop()
		}
	}()
	cutShort := func() {
		if !exited.Load() {
			cut.Store(true) // before any signal: every report a signal causes is read after this
		}
		end()
	}
	reports, reported := io.Pipe()
	var carried sync.WaitGroup
	carried.Go(func() { p.auditCalls(reports, token, busy, &cut) })
	done := make(chan struct{})
	reading.Go(func() {
		queue.drainTo(brokerInput{link}, func() { _ = link.send('z', nil) }) // the client ended its input: say so, and keep reading what the session still says
	})
	reading.Go(func() { pumpSession(conn, queue, busy, stderr, &reading, cutShort) })
	reading.Go(func() {
		idle := orDefault(p.Idle, pipeIdle)
		busy.watch(done, idle, func() {
			stderr.say(fmt.Sprintf("session closed after %s idle", idle))
			cutShort()
		})
	})
	code := 1
	var head [5]byte
	for {
		if _, err = io.ReadFull(broker, head[:]); err != nil {
			break
		}
		size := binary.BigEndian.Uint32(head[1:])
		if size > brokerFrameMax {
			p.warn(ctx, "mcp pipe: broker frame", errors.New("too large"))
			break
		}
		payload := make([]byte, size)
		if _, err = io.ReadFull(broker, payload); err != nil {
			break
		}
		if head[0] == 'x' {
			if len(payload) == 4 {
				code = int(int32(binary.BigEndian.Uint32(payload))) // #nosec G115 -- an exit code
			}
			break
		}
		switch head[0] { //nolint:gosec // G602: head has five bytes and was read in full
		case 'o':
			_, _ = stdout.Write(payload)
		case 'e':
			_, _ = stderr.Write(payload)
		case 'a':
			_, _ = reported.Write(payload)
		}
	}
	exited.Store(true)
	close(done)
	queue.close()
	_ = reported.Close()
	carried.Wait()
	_ = stdout.send(wire.Exit{Code: code}) // fails when the connection was cut: nobody is there
}

// pipeAuthority is who a session acts for: the grant's scopes a Code Mode session understands, minus admin for a pinned grant
// (a pinned token is never an administrator: its device pin must hold for everything a script names, REVIEW-1676-1678-1679),
// and the devices it is pinned to.
func pipeAuthority(grant https.Grant) (MCPAuthority, error) {
	pinned := len(grant.Devices) > 0
	// The id is stable for one credential and never the secret: a hash of its name and the grant's key.
	id := sha256.Sum256([]byte(string(grant.Name) + "\x00" + strconv.FormatUint(grant.Key, 10)))
	a := MCPAuthority{Name: string(grant.Name), Hash: hex.EncodeToString(id[:])}
	for _, scope := range grant.Scopes {
		name := string(scope)
		if slices.Contains(mcpAuthScopes, name) && !slices.Contains(a.Scopes, name) && (!pinned || name != string(ScopeAdmin)) {
			a.Scopes = append(a.Scopes, name)
		}
	}
	for _, device := range grant.Devices {
		a.Devices = append(a.Devices, string(device))
	}
	if len(a.Scopes) == 0 {
		return a, errors.New("this token has no permission an MCP session can use (it needs drive)")
	}
	if err := a.check(); err != nil {
		return a, err
	}
	return a, nil
}

// brokerLink writes serve's frames to the broker: a kind byte ('i' input, 'z' the end of the input, 'k' a cut), a length, the
// payload. A write that cannot finish in a minute fails, so a broker that stopped reading cannot hold serve.
type brokerLink struct {
	conn net.Conn
	mu   sync.Mutex
}

func (l *brokerLink) send(kind byte, payload []byte) error {
	buf := make([]byte, 5+len(payload))
	buf[0] = kind
	binary.BigEndian.PutUint32(buf[1:], uint32(len(payload))) // #nosec G115 -- bounded by mcpFrameMax
	copy(buf[5:], payload)
	l.mu.Lock()
	defer l.mu.Unlock()
	_ = l.conn.SetWriteDeadline(time.Now().Add(time.Minute))
	_, err := l.conn.Write(buf)
	return err //nolint:wrapcheck // the connection's own error
}

// brokerInput is the session's input as frames.
type brokerInput struct{ link *brokerLink }

func (w brokerInput) Write(p []byte) (int, error) {
	for sent := 0; sent < len(p); {
		n := min(len(p)-sent, mcpFrameMax)
		if err := w.link.send('i', p[sent:sent+n]); err != nil {
			return sent, err
		}
		sent += n
	}
	return len(p), nil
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
