//go:build linux

package serve

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/session"
)

const (
	// mcpRequestLine bounds the request line of a session.
	mcpRequestLine = 4096
	// mcpFrameMax bounds one frame serve sends: input is carried in pipeChunk pieces.
	mcpFrameMax = pipeChunk
	// mcpAuthEnv carries the authority of a scoped token to the session's tool calls (frostline_run_policy.MCP_AUTH_ENV).
	mcpAuthEnv = "FROSTLINE_MCP_RUN_AUTH"
	// mcpMemberMax is how many sessions one broker runs at once; serve admits fewer (pipeMember), so this only bounds a
	// serve that has lost count.
	mcpMemberMax = pipeMember + 4
)

// The scopes a session's authority may carry (frostline_run_policy.SCOPES). `forward` is a serve scope, not a Code Mode one.
var mcpAuthScopes = []string{"drive", "install", "admin"} //nolint:gochecknoglobals // a constant list

var (
	mcpDevice = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,39}$`)   //nolint:gochecknoglobals // a compiled constant
	mcpGrace  = regexp.MustCompile(`^[0-9]{1,5}$`)                      //nolint:gochecknoglobals // a compiled constant
	mcpName   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`) //nolint:gochecknoglobals // a token's name, as the store allows
	mcpHash   = regexp.MustCompile(`^[a-f0-9]{64}$`)                    //nolint:gochecknoglobals // a credential's id
)

// MCPWords are the options of one session: what serve may choose, and nothing else.
type MCPWords struct {
	Device  string
	Session string
	Grace   string // "" when none was given
	Keep    bool
}

// Argv is the front's argv for the session.
func (w MCPWords) Argv() []string {
	var argv []string
	if w.Device != "" {
		argv = append(argv, "--device="+w.Device)
	}
	argv = append(argv, "mcp", "--client-files") // execute's file is read on the agent's machine, never here
	if w.Session != "" {
		argv = append(argv, "--session="+w.Session)
	}
	if w.Keep {
		argv = append(argv, "--keep")
	}
	if w.Grace != "" {
		argv = append(argv, "--grace="+w.Grace)
	}
	return argv
}

// ParseMCPWords reads the words of a session as the broker wants them: exactly the shape Argv makes, each word checked.
// The broker rebuilds the front's argv from the result, so no other word reaches the front.
func ParseMCPWords(argv []string) (MCPWords, error) {
	var w MCPWords
	rest := argv
	if len(rest) > 0 {
		if device, ok := strings.CutPrefix(rest[0], "--device="); ok {
			if !mcpDevice.MatchString(device) {
				return w, errors.New("a device name is letters, digits and - (at most 40)")
			}
			w.Device, rest = device, rest[1:]
		}
	}
	if len(rest) < 2 || rest[0] != "mcp" || rest[1] != "--client-files" {
		return w, errors.New("mcp: the session's words are not the ones the box carries")
	}
	for _, word := range rest[2:] {
		switch {
		case word == "--keep" && !w.Keep:
			w.Keep = true
		case strings.HasPrefix(word, "--session=") && w.Session == "":
			w.Session = strings.TrimPrefix(word, "--session=")
			if !session.Valid(w.Session) {
				return w, errors.New("invalid session id")
			}
		case strings.HasPrefix(word, "--grace=") && w.Grace == "":
			w.Grace = strings.TrimPrefix(word, "--grace=")
			if !mcpGrace.MatchString(w.Grace) {
				return w, errors.New("a grace is a number of seconds")
			}
		default:
			return w, fmt.Errorf("mcp takes --device, --session, --keep and --grace, not %q", clipText(word))
		}
	}
	return w, nil
}

// MCPAuthority is who a session acts for: the token (its name and a stable id of its credential), its scopes, and the devices it
// is pinned to. Code Mode keeps each token's files, quota and sessions apart by the name and the id.
type MCPAuthority struct {
	Name    string   `json:"name"`
	Hash    string   `json:"hash"`
	Scopes  []string `json:"scopes"`
	Devices []string `json:"devices"`
}

// tokenState is the folder of a token's own state under the broker's: its sessions, their keepers and its Code Mode files. A token
// revoked and made again under the same name has another id, so it starts empty and never resumes the old one's sessions.
func (a *MCPAuthority) tokenState() string { return a.Name + "-" + a.Hash[:12] }

// check refuses an authority the broker would not build.
func (a *MCPAuthority) check() error {
	if !mcpName.MatchString(a.Name) || !mcpHash.MatchString(a.Hash) {
		return errors.New("a session needs its token's name and id")
	}
	if len(a.Scopes) == 0 || len(a.Scopes) > len(mcpAuthScopes) {
		return errors.New("a session needs a scope")
	}
	for _, s := range a.Scopes {
		if !slices.Contains(mcpAuthScopes, s) {
			return fmt.Errorf("unknown scope %q", clipText(s))
		}
	}
	if len(a.Devices) > 16 {
		return errors.New("too many pinned devices")
	}
	for _, d := range a.Devices {
		if !mcpDevice.MatchString(d) {
			return errors.New("a device name is letters, digits and - (at most 40)")
		}
	}
	return nil
}

// admin is an authority that needs no policy: the administrator's, with no device pin.
func (a *MCPAuthority) admin() bool { return slices.Contains(a.Scopes, "admin") && len(a.Devices) == 0 }

// env is the variable the session's tool calls read their policy from; "" for an administrator.
func (a *MCPAuthority) env(uid int) string {
	if a.admin() {
		return ""
	}
	scopes := slices.DeleteFunc(slices.Clone(a.Scopes), func(s string) bool { return s == "admin" && len(a.Devices) > 0 }) // a pinned grant is never an administrator
	record, _ := json.Marshal(map[string]any{"uid": uid, "name": a.Name, "hash": a.Hash, "scopes": scopes, "devices": append([]string{}, a.Devices...)})
	return mcpAuthEnv + "=" + string(record)
}

// MCPBroker is a member's MCP broker (frostline-mcp-broker.service, a user unit of the member): the one place a member's
// `frostline mcp` session is started from. Serve execs nothing, so the session, whose tool calls run the kit's Python, lives in a
// unit that is allowed to. The broker runs as the member, on a socket in the member's own runtime directory (0600), and accepts
// only its own member's serve (the peer's uid is the broker's and its cgroup is the member's serve user unit, as for the forward
// broker). It runs exactly one program, the front,
// with an argv it rebuilds from checked words, in a private folder and an environment it builds itself.
//
// It owns every process of a session. When serve's connection closes, or serve says to cut, the session's input is dropped
// and closed and every process of it gets SIGTERM, then SIGKILL after Grace (reap); a session that ends by itself is swept the
// same way. Only a session keeper, which takes the device down later, stays.
type MCPBroker struct {
	Log      *slog.Logger // nil discards
	Front    string       // the front binary to run
	Dir      string       // each session works in a new private folder under it ("" is the system's temporary folder)
	State    string       // each token's own state (sessions, Code Mode files) is a folder under it, XDG_STATE_HOME ("" leaves the environment as it is)
	Cgroup   string       // the peer's required /proc/PID/cgroup line, without the newline (the member's serve unit: MemberCgroup)
	Env      []string     // the broker's environment
	Grace    time.Duration
	Max      int // sessions at once (mcpMemberMax)
	stdinCap int // queued input over this ends a session (tests set less)
	running  int
	mu       sync.Mutex
}

// Serve accepts connections until ctx ends.
func (b *MCPBroker) Serve(ctx context.Context, listener *net.UnixListener) error {
	return serveBroker(ctx, listener, b.handle, "mcp broker")
}

func (b *MCPBroker) acquire() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.running >= orDefault(b.Max, mcpMemberMax) {
		return false
	}
	b.running++
	return true
}

func (b *MCPBroker) release() {
	b.mu.Lock()
	b.running--
	b.mu.Unlock()
}

// mcpRequest is the one line serve sends first: the session's words and whose authority it has.
type mcpRequest struct {
	Argv    []string `json:"argv"`
	Name    string   `json:"name"`
	Hash    string   `json:"hash"`
	Scopes  []string `json:"scopes"`
	Devices []string `json:"devices"`
}

func (b *MCPBroker) handle(ctx context.Context, conn *net.UnixConn) {
	defer func() { _ = conn.Close() }()
	if !peerIsServe(conn, b.Cgroup) {
		b.warn(ctx, "mcp broker: refused peer", nil)
		return
	}
	_ = conn.SetReadDeadline(time.Now().Add(10 * time.Second))
	reader := bufio.NewReaderSize(conn, mcpRequestLine)
	line, err := reader.ReadSlice('\n')
	var request mcpRequest
	if err != nil || json.Unmarshal(line, &request) != nil {
		b.warn(ctx, "mcp broker: bad request", err)
		return
	}
	_ = conn.SetReadDeadline(time.Time{})
	out := &brokerOut{conn: conn}
	words, werr := ParseMCPWords(request.Argv)
	authority := MCPAuthority{Name: request.Name, Hash: request.Hash, Scopes: request.Scopes, Devices: request.Devices}
	if werr == nil {
		werr = authority.check()
	}
	if werr != nil {
		_ = out.send('e', []byte("frostline mcp: "+werr.Error()+"\n"))
		out.exit(2)
		return
	}
	if !b.acquire() {
		_ = out.send('e', []byte("frostline mcp: the box has its limit of MCP sessions open\n"))
		out.exit(1)
		return
	}
	defer b.release()
	b.run(ctx, reader, conn, out, words, &authority)
}

// frameWriter sends what it is given as frames of one kind.
type frameWriter struct {
	out  *brokerOut
	kind byte
}

func (w frameWriter) Write(p []byte) (int, error) {
	for sent := 0; sent < len(p); {
		n := min(len(p)-sent, brokerFrameMax)
		if err := w.out.send(w.kind, p[sent:sent+n]); err != nil {
			return sent, err
		}
		sent += n
	}
	return len(p), nil
}

func (b *MCPBroker) run(ctx context.Context, reader *bufio.Reader, conn *net.UnixConn, out *brokerOut, words MCPWords, authority *MCPAuthority) {
	failed := func(err error) {
		b.warn(ctx, "mcp broker: start", err)
		_ = out.send('e', []byte("frostline mcp: the box could not start the MCP server\n"))
		out.exit(1)
	}
	dir, err := os.MkdirTemp(b.Dir, "mcp-session-*")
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
	env := pipeEnv(b.Env, id)
	if b.State != "" { // a token's sessions are a scope of their own; a session id is the account's once, so a token cannot start an id another scope has (session.Store.start)
		home := filepath.Join(b.State, authority.tokenState())
		if err = os.MkdirAll(home, 0o700); err != nil {
			failed(err)
			return
		}
		env = append(slices.DeleteFunc(env, func(e string) bool {
			return strings.HasPrefix(e, "XDG_STATE_HOME=") || strings.HasPrefix(e, session.ScopeEnv+"=")
		}), "XDG_STATE_HOME="+home, session.ScopeEnv+"="+authority.tokenState()) // its session records: a scope the core reads too
	}
	if value := authority.env(os.Getuid()); value != "" {
		env = append(env, value)
	}
	// The session ends with its connection, in steps (reap), never at once with a context.
	command := exec.CommandContext(context.WithoutCancel(ctx), b.Front, words.Argv()...) // #nosec G204 -- the box's own front with checked words
	command.Dir = dir
	command.Env = env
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
	queue := newPipeIn(orDefault(b.stdinCap, pipeStdinCap))
	end := sync.OnceFunc(func() {
		queue.discard()
		if left := reap(context.WithoutCancel(ctx), id, orDefault(b.Grace, pipeGrace)); left > 0 {
			b.warn(ctx, "mcp broker: processes outlived SIGKILL", fmt.Errorf("%d of session %s", left, id))
		}
	})
	ended := make(chan struct{}) // the session's processes are gone
	var carried, reading sync.WaitGroup
	for i, kind := range []byte{'o', 'e', 'a'} {
		from, to := streams[i].read, frameWriter{out, kind}
		carried.Go(func() {
			if _, cerr := io.Copy(to, afterEnd{from, ended}); cerr != nil {
				_ = from.Close() // nobody takes it any more: the front's next write fails instead of blocking
			}
		})
	}
	reading.Go(func() { queue.drain(input) })
	reading.Go(func() {
		b.pump(reader, queue, func(message string) { _ = out.send('e', []byte("frostline mcp: "+message+"\n")) }, end)
	})
	waitErr := command.Wait()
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
		b.warn(ctx, "mcp broker: wait", waitErr)
	}
	out.exit(code)
	_ = conn.CloseWrite()
	_ = conn.SetReadDeadline(time.Now()) // wakes pump, which only reads
	reading.Wait()
}

// pump reads serve's frames: 'i' input for the front, 'z' the end of the input, 'k' a cut. Any end of the connection that did
// not follow the session's own end cuts it too: it is a serve that stopped, or was stopped.
func (b *MCPBroker) pump(reader *bufio.Reader, queue *pipeIn, say func(string), cut func()) {
	defer cut()
	head := make([]byte, 5)
	for {
		if _, err := io.ReadFull(reader, head); err != nil {
			return
		}
		size := binary.BigEndian.Uint32(head[1:])
		if size > mcpFrameMax {
			return
		}
		payload := make([]byte, size)
		if _, err := io.ReadFull(reader, payload); err != nil {
			return
		}
		switch head[0] {
		case 'i':
			if !queue.push(payload) {
				say(fmt.Sprintf("more than %d MiB of input queued while a tool call ran; session ended", queue.limit>>20))
				return
			}
		case 'z':
			queue.close()
		default: // 'k', or a frame serve never sends
			return
		}
	}
}

func (b *MCPBroker) warn(ctx context.Context, message string, err error) {
	if b.Log != nil {
		b.Log.WarnContext(ctx, message, "err", err)
	}
}

// keepEnv is the environment a started program may take from the broker's: PATH, the account's home and language, the kit's
// own variables and XDG_*. Nothing else (a variable that names an origin, a policy or a preload) reaches it.
func keepEnv(base []string) []string {
	return slices.DeleteFunc(slices.Clone(base), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return !slices.Contains(pipeKeeps, name) &&
			!slices.ContainsFunc(pipeKeepPrefixes, func(prefix string) bool { return strings.HasPrefix(name, prefix) })
	})
}

// pipeEnv is the front's environment: what it keeps of the broker's, the pipe's id and the descriptor of its tool audit.
func pipeEnv(base []string, id string) []string {
	return append(keepEnv(base), session.PipeEnv+"="+id, session.PipeAuditEnv+"=3") // 3: the first of exec's ExtraFiles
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
