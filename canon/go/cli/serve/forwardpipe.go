//go:build linux

package serve

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"regexp"
	"strconv"
	"sync"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
)

const (
	// fwdMember is the account's open forwards, whatever token holds them: the arbiter's per-member lease limit, which one laptop
	// `rn up` (Metro's forward and up to rn.MaxBackends more, all on the laptop's one token) must fit. There is no per-token limit.
	fwdMember = 8
	// fwdEnds says in the refusal's message how a forward is freed: `down` ends a device's `rn up` session and every forward it holds; a `net forward`
	// outlives `down` and is ended by its own command.
	fwdEnds = "frostline device list, then frostline --device NAME down (ends that device's rn up and its forwards); " +
		"frostline net status, then frostline net forward PORT --end (ends a net forward)"
	// fwdStdinCap bounds the laptop's frames waiting for the broker: a push past it waits (serve stops reading the call, so the
	// transport holds the laptop back); it never grows.
	fwdStdinCap = 1 << 20
	// brokerLine bounds the one request line serve sends the broker.
	brokerLine = 4096
)

// A forward id is lower-case letters, digits and - (frostline_forward.ID_RE); a name is a host name (NAME_RE); a device is a device
// name. Checked by serve before the broker is asked, and again by the broker (the same function), so that nothing a caller chose
// reaches the agent's command line unchecked.
var (
	fwdID     = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,31}$`)                                                   //nolint:gochecknoglobals // a compiled constant
	fwdName   = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*$`) //nolint:gochecknoglobals // a compiled constant
	fwdDevice = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]{0,39}$`)                                             //nolint:gochecknoglobals // a compiled constant
)

// ForwardPipe is the box end of a laptop's forward: the https.Pipe for `_forward-agent`. Serve execs nothing, so it asks the member's
// own forward broker (frostline-forward-broker.service, a separate user unit of the member; REVIEW-1704) to run the member's own
// forward agent (`frostline --device D _forward-agent ...`: on a team box the agent asks the arbiter for the lease, the nft guard
// and the per-device loopback address; on a personal box it binds its own listener), and carries the agent's standard streams over
// the call, so the transport's token, scope, device pin, revocation and audit apply to the forward as to any call. The agent
// speaks the Mux on stdin and stdout; serve reads none of it.
//
// What ends a forward is the broker's to do: when serve closes the broker's connection (a client that ends its input, a dropped
// client, a revoke, serve stopping or dying) the broker closes the agent's input, then sends SIGTERM and SIGKILL to its group
// (the agent itself ends when its input does). Serve only closes the socket.
type ForwardPipe struct {
	Log    *slog.Logger  // nil discards
	Audit  https.Auditor // required: Open refuses without it, so that no forward holds a lease unrecorded
	quiet  chan struct{} // closed when the last open forward ends; nil while none is open
	Socket string        // the member's forward broker socket (ForwardSocket(RuntimeDir()) when empty)
	Limit  int           // open forwards of all tokens (default 8)
	total  int
	mu     sync.Mutex
}

var errNoForwardAuditor = errors.New("serve: the forward pipe has no auditor, so it opens no forward")

// Wait blocks until every forward open now has ended. Call it after the server has closed its streams.
func (p *ForwardPipe) Wait() {
	p.mu.Lock()
	quiet := p.quiet
	p.mu.Unlock()
	if quiet != nil {
		<-quiet
	}
}

// Open returns the transport's end of a new forward for grant, which counts against grant's limit until its broker connection is gone.
func (p *ForwardPipe) Open(ctx context.Context, grant https.Grant) (*wire.Conn, error) {
	if p.Audit == nil {
		return nil, errNoForwardAuditor
	}
	if err := p.acquire(); err != nil {
		return nil, err
	}
	near, inner, err := pipeConns()
	if err != nil {
		p.release()
		return nil, err
	}
	keep := context.WithoutCancel(ctx) // a cancelled context ends the forward through the broker, in steps
	go func() {
		defer p.release()
		p.serve(keep, inner, grant)
	}()
	return near, nil
}

func (p *ForwardPipe) acquire() error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if member := orDefault(p.Limit, fwdMember); p.total >= member {
		return fmt.Errorf("%w: this account has %d forwards open, its limit; end one first: %s", https.ErrPipeBusy, member, fwdEnds)
	}
	if p.total++; p.total == 1 {
		p.quiet = make(chan struct{})
	}
	return nil
}

func (p *ForwardPipe) release() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.total--; p.total == 0 {
		close(p.quiet)
		p.quiet = nil
	}
}

// ForwardWords are the agent's arguments, once checked.
type ForwardWords struct {
	Device    string
	ID        string
	Name      string
	Port      int
	Localhost bool
}

// AgentArgv is the front's argument list for the agent: the device as the front's own option, then the hidden `_forward-agent` step and its flags.
func (w ForwardWords) AgentArgv() []string {
	var argv []string
	if w.Device != "" {
		argv = append(argv, "--device", w.Device)
	}
	return append(append(argv, "_forward-agent"), w.flags()...)
}

// Argv is the argument list serve sends its broker: the device, then the agent's own options (what ParseForwardWords reads).
func (w ForwardWords) Argv() []string {
	var argv []string
	if w.Device != "" {
		argv = append(argv, "--device", w.Device)
	}
	return append(argv, w.flags()...)
}

// flags are the agent's own options.
func (w ForwardWords) flags() []string {
	argv := []string{"--id", w.ID, "--port", strconv.Itoa(w.Port)}
	if w.Name != "" {
		argv = append(argv, "--name", w.Name)
	}
	if w.Localhost {
		argv = append(argv, "--localhost")
	}
	return argv
}

// ParseForwardWords checks an agent argument list and returns it as words. Serve checks what a caller sent with it, and the
// broker checks what serve sent with it again: the same function, so one rule decides both.
func ParseForwardWords(argv []string) (ForwardWords, error) {
	var w ForwardWords
	seen := map[string]bool{}
	for i := 0; i < len(argv); i++ {
		key := argv[i]
		if seen[key] {
			return w, fmt.Errorf("forward: %s twice", key)
		}
		seen[key] = true
		if key == "--localhost" {
			w.Localhost = true
			continue
		}
		if i+1 >= len(argv) {
			return w, fmt.Errorf("forward: %s takes a value", key)
		}
		i++
		switch key {
		case "--device":
			w.Device = argv[i]
		case "--id":
			w.ID = argv[i]
		case "--name":
			w.Name = argv[i]
		case "--port":
			port, err := strconv.Atoi(argv[i])
			if err != nil || strconv.Itoa(port) != argv[i] {
				return w, errors.New("a port is 1-65535")
			}
			w.Port = port
		default:
			return w, fmt.Errorf("_forward-agent takes --device, --id, --port, --name and --localhost, not %q", clipText(key))
		}
	}
	switch {
	case w.Device != "" && !fwdDevice.MatchString(w.Device):
		return w, errors.New("a device name is letters, digits and - (at most 40)")
	case !fwdID.MatchString(w.ID):
		return w, errors.New("a forward id is lower-case letters, digits and - (at most 32)")
	case w.Port < 1 || w.Port > 65535:
		return w, errors.New("a port is 1-65535")
	case w.Name != "" && (len(w.Name) > 253 || !fwdName.MatchString(w.Name)):
		return w, errors.New("--name is not a host name")
	}
	return w, nil
}

func clipText(s string) string { return s[:min(len(s), 40)] }

// forwardArgv is the broker's argument list: the call's device, then the agent's own options, each checked. The transport forces
// the device to the pinned one for a pinned token only; an unpinned forward token names its own device, which is always one of
// the member's own (the broker runs as the member, and the arbiter derives the lease's address from the member's uid).
func forwardArgv(call *wire.Call) ([]string, error) {
	var given map[string]json.RawMessage
	if err := json.Unmarshal(call.Args, &given); err != nil {
		return nil, fmt.Errorf("unknown forward options: %w", err)
	}
	var options struct {
		Port      *int   `json:"port"`
		ID        string `json:"id"`
		Name      string `json:"name"`
		Localhost bool   `json:"localhost"`
	}
	for key, raw := range given {
		switch key {
		case "id", "port", "name", "localhost":
		default: // an option serve does not carry may be present and unset (the front sends every flag), never set
			if text := string(raw); text != "null" && text != "false" && text != `""` {
				return nil, fmt.Errorf("_forward-agent takes --id, --port, --name and --localhost, not %q", clipText(key))
			}
		}
	}
	if err := json.Unmarshal(call.Args, &options); err != nil {
		return nil, fmt.Errorf("unknown forward options: %w", err)
	}
	if len(call.FDs) > 0 {
		return nil, errors.New("forward takes no files")
	}
	if options.Port == nil {
		return nil, errors.New("a port is 1-65535")
	}
	w := ForwardWords{Device: string(call.Device), ID: options.ID, Port: *options.Port, Name: options.Name, Localhost: options.Localhost}
	argv := w.Argv()
	if _, err := ParseForwardWords(argv); err != nil {
		return nil, err
	}
	return argv, nil
}

func (p *ForwardPipe) serve(ctx context.Context, conn *wire.Conn, grant https.Grant) {
	var reading sync.WaitGroup
	defer reading.Wait()
	defer func() { _ = conn.Close() }()
	first, files, err := conn.Recv()
	for _, f := range files {
		_ = f.Close()
	}
	call, ok := first.(wire.Call)
	if err != nil || !ok || conn.SetReadDeadline(time.Time{}) != nil {
		p.warn(ctx, "forward pipe: no call frame", err)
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
	argv, err := forwardArgv(&call)
	if err != nil {
		refuse(err.Error(), 2)
		return
	}
	started := time.Now()
	verb := wire.VerbName(fmt.Sprintf("_forward-agent id=%s port=%d", argvValue(argv, "--id"), argvPort(argv)))
	event := https.Event{At: started, Token: grant.Name, Route: "forward", Verb: verb, Device: call.Device, Outcome: "started"}
	p.Audit.Record(&event)    // a lease can last for hours: it is on the record from its start, not only at its end
	ended := func(code int) { // every path after "started" ends on the record, whether or not a lease was ever made
		p.Audit.Record(&https.Event{At: time.Now(), Token: grant.Name, Route: "forward", Verb: verb, Device: call.Device, Outcome: "ended", Exit: code, Elapsed: time.Since(started)})
	}
	dialer := net.Dialer{Timeout: 10 * time.Second}
	broker, err := dialer.DialContext(ctx, "unix", orDefaultString(p.Socket, ForwardSocket(RuntimeDir())))
	if err != nil {
		p.warn(ctx, "forward pipe: broker", err)
		refuse("the box could not start the forward (its forward broker is not answering)", 1)
		ended(1)
		return
	}
	defer func() { _ = broker.Close() }()
	request, _ := json.Marshal(map[string][]string{"argv": argv})
	if _, err = broker.Write(append(request, '\n')); err != nil {
		p.warn(ctx, "forward pipe: broker request", err)
		refuse(forwardNoAnswer, 1) // a broker that refuses this peer hangs up unread, so it can be gone before the request is written
		ended(1)
		return
	}
	ended(p.relay(ctx, &fwdRun{conn: conn, broker: broker, stdout: stdout, stderr: stderr, reading: &reading}))
}

// forwardNoAnswer is what a call is told when its broker hangs up without the command's exit: it refused this peer, or went away.
const forwardNoAnswer = "the forward ended without an answer from its broker"

// argvValue is the value after a flag of a checked broker argument list ("" when absent).
func argvValue(argv []string, flag string) string {
	for i := 0; i+1 < len(argv); i++ {
		if argv[i] == flag {
			return argv[i+1]
		}
	}
	return ""
}

func argvPort(argv []string) int {
	port, _ := strconv.Atoi(argvValue(argv, "--port"))
	return port
}

// fwdRun is one forward's two connections.
type fwdRun struct {
	conn    *wire.Conn
	broker  net.Conn
	stdout  pipeOut
	stderr  pipeOut
	reading *sync.WaitGroup
}

// relay carries the broker's output frames to the call and the call's stdin frames to the broker, and returns the agent's exit.
func (p *ForwardPipe) relay(ctx context.Context, r *fwdRun) int {
	queue := newPipeIn(fwdStdinCap)
	var cut sync.Once
	end := func() { // serve's whole part in ending a forward: hang up on the broker, which does the rest
		cut.Do(func() {
			queue.discard()
			_ = r.broker.Close()
		})
	}
	r.reading.Go(func() {
		queue.drainTo(r.broker, func() { // the client ended its input: say so, and keep reading what the agent still says
			if half, ok := r.broker.(interface{ CloseWrite() error }); ok {
				_ = half.CloseWrite()
			}
		})
	})
	r.reading.Go(func() { pumpForward(r.conn, queue, end) })
	code := 1
	head := make([]byte, 5)
	for {
		if _, err := io.ReadFull(r.broker, head); err != nil {
			break
		}
		size := binary.BigEndian.Uint32(head[1:])
		if size > brokerFrameMax {
			p.warn(ctx, "forward pipe: broker frame", errors.New("too large"))
			break
		}
		payload := make([]byte, size)
		if _, err := io.ReadFull(r.broker, payload); err != nil {
			break
		}
		switch head[0] {
		case 'o':
			_, _ = r.stdout.Write(payload)
		case 'e':
			_, _ = r.stderr.Write(payload)
		case 'x':
			if len(payload) == 4 {
				code = int(int32(binary.BigEndian.Uint32(payload))) // #nosec G115 -- an exit code
			}
			end()
			_ = r.stdout.send(wire.Exit{Code: code})
			return code
		}
	}
	end()
	r.stderr.say(forwardNoAnswer)
	_ = r.stdout.send(wire.Exit{Code: code}) // fails when the connection was cut: nobody is there
	return code
}

// pumpForward reads the client's frames until the connection closes. Stdin frames are queued for the broker (a full queue holds
// the read back); a client that ends its input ends it; any other end of the connection cuts the forward.
func pumpForward(conn *wire.Conn, queue *pipeIn, end func()) {
	for {
		frame, files, err := conn.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			end()
			return
		}
		switch v := frame.(type) {
		case wire.Stdin:
			if !queue.pushWait(v.B64) {
				return // the queue was closed: the forward is over
			}
		case wire.StdinEOF:
			queue.close()
		default:
			end()
			return
		}
	}
}

func orDefaultString(value, fallback string) string {
	if value == "" {
		return fallback
	}
	return value
}

func (p *ForwardPipe) warn(ctx context.Context, message string, err error) {
	if p.Log != nil {
		p.Log.WarnContext(ctx, message, "err", err)
	}
}
