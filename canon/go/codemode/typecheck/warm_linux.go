package typecheck

// A session's compiler kept running between its checks: `tsc --lsp --stdio`, in the cold check's jail and in a scope of its
// own. MEASURED on the arm64 lab (kit 4.38.46): a cold check's compiler is 40 ms of a 51 ms new-script run, a warm one 1 ms.

import (
	"bufio"
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// WarmIdle ends a warm checker that no check has used for this long; the next check starts another.
const WarmIdle = 5 * time.Minute

// maxFrame bounds one message from the warm checker.
const maxFrame = 1 << 20

// serverProperties are a warm checker's scope limits: a cold check's, for a life of up to half an hour.
var serverProperties = []string{"MemoryMax=512M", "MemorySwapMax=0", "TasksMax=64", "CPUQuota=200%", "RuntimeMaxSec=1800", "OOMPolicy=kill"}

var (
	errBusy   = errors.New("the warm checker is checking another script")
	errClosed = errors.New("the warm checker was closed")
	errServer = errors.New("the warm checker did not answer")
	errNoSeat = errors.New("every warm checker seat of the account is taken")
)

// project is the warm checker's tsconfig.json: the cold check's options (options, and --allowJs --checkJs, which change
// nothing for a .ts file) and the four files.
const project = `{"compilerOptions": {"noEmit": true, "strict": false, "target": "es2023", "lib": ["es2023"], "types": [], ` +
	`"noResolve": true, "skipLibCheck": true, "allowJs": true, "checkJs": true}, ` +
	`"files": ["fl.check.d.ts", "session.d.ts", "script.js", "script.ts"]}` + "\n"

// Warm checks a session's scripts with one compiler that stays running between them, and is a Compiler for the checks it
// cannot make: those run Cold. Its first check starts it; a check that fails, takes longer than the check allows or comes
// while another runs goes to Cold, and a failed checker is ended (the next check starts another). Close ends it.
type Warm struct { //nolint:govet // read order
	used   time.Time
	Cold   *Pinned
	server *server
	idle   *time.Timer
	// Seat takes one of the account's warm checker seats, held while the checker runs, without waiting: ok is false when every
	// seat is taken, and the check runs cold. nil: no seat is needed (SEC-3449 FU-2: brokercmd.WarmSeat bounds the resident
	// checkers of an account however many sessions it opens).
	Seat func() (release func(), ok bool)
	// Idle ends the checker this long after its last check (0: WarmIdle).
	Idle time.Duration
	// mu is held by the check that uses the checker, from its start to its answer.
	mu sync.Mutex
	// ending guards the two below, so that Close reaches a check that holds mu.
	ending    sync.Mutex
	interrupt context.CancelFunc // ends the last check that began
	closed    bool
}

// Prepare starts the checker and gives it surface, so that a session's first check finds it ready.
func (w *Warm) Prepare(ctx context.Context, surface *Surface) error {
	_, err := w.diagnose(ctx, map[string]string{"fl.check.d.ts": surface.Declarations, "session.d.ts": sessionDeclarations(nil, false), "script.js": ""})
	return err
}

// Run is a cold check.
func (w *Warm) Run(ctx context.Context, folder string, args []string) (output []byte, status int, err error) {
	return w.Cold.Run(ctx, folder, args)
}

// Close ends the warm checker; later checks run cold. It does not wait for a check: one that still runs is ended, and so is a
// checker that is only starting. A systemd that is slow to give it its scope would else hold a closed session open for as long
// as Prepare may take (MEASURED: 10 s from the end of `frostline mcp`'s input to its exit).
func (w *Warm) Close() error {
	w.ending.Lock()
	w.closed = true
	if w.interrupt != nil {
		w.interrupt()
	}
	w.ending.Unlock()
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.stop()
}

// begin is the context of a check that starts now: Close ends it. done lets go of it.
func (w *Warm) begin(ctx context.Context) (bounded context.Context, done context.CancelFunc, err error) {
	w.ending.Lock()
	defer w.ending.Unlock()
	if w.closed {
		return nil, nil, errClosed
	}
	bounded, w.interrupt = context.WithCancel(ctx)
	return bounded, w.interrupt, nil
}

func (w *Warm) stop() error {
	if w.idle != nil {
		w.idle.Stop()
	}
	if w.server == nil {
		return nil
	}
	err := w.server.end()
	w.server = nil
	return err
}

// diagnose is what the compiler says of files (name, content), by the warm checker.
func (w *Warm) diagnose(ctx context.Context, files map[string]string) ([]finding, error) { //nolint:unparam // check reads it through warmCompiler
	if !w.mu.TryLock() {
		return nil, errBusy
	}
	defer w.mu.Unlock()
	ctx, done, closed := w.begin(ctx)
	if closed != nil {
		return nil, closed
	}
	defer done()
	stages, began := StagesOf(ctx), time.Now()
	if w.server == nil {
		started, err := w.start(ctx)
		stages.Since("start", began)
		if err != nil {
			return nil, err
		}
		w.server, began = started, time.Now()
	}
	found, err := w.server.check(ctx, files)
	stages.Since("compiler", began)
	if err != nil {
		return nil, errors.Join(err, w.stop())
	}
	w.used = time.Now()
	idle := cmp.Or(w.Idle, WarmIdle)
	if w.idle == nil {
		w.idle = time.AfterFunc(idle, w.whenIdle)
	} else {
		w.idle.Reset(idle)
	}
	return found, nil
}

// whenIdle ends the checker unless a check used it since the timer was set.
func (w *Warm) whenIdle() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if idle := cmp.Or(w.Idle, WarmIdle); time.Since(w.used) < idle {
		w.idle.Reset(idle - time.Since(w.used))
		return
	}
	_ = w.stop() // nothing waits for it: the next check starts another
}

// server is one running warm checker and what it holds of each file.
type server struct {
	command *exec.Cmd
	in      *os.File
	out     *bufio.Reader
	exited  chan struct{}
	texts   map[string]string
	release func() // its seat
	folder  string
	version int
	next    int
}

// start starts a warm checker in a new check folder and asks it to begin.
func (w *Warm) start(ctx context.Context) (started *server, err error) {
	release := func() {}
	if w.Seat != nil {
		var ok bool
		if release, ok = w.Seat(); !ok {
			return nil, errNoSeat
		}
		release = sync.OnceFunc(release) // a server that fails to begin ends, and so frees it, before this returns
	}
	defer func() {
		if started == nil {
			release()
		}
	}()
	compiler, err := w.Cold.verified()
	if err != nil {
		return nil, err
	}
	defer func() { err = errors.Join(err, compiler.Close()) }()
	folder, err := os.MkdirTemp(os.Getenv("XDG_RUNTIME_DIR"), CheckFolderPrefix+"*")
	if err != nil {
		return nil, fmt.Errorf("make the warm checker's folder: %w", err)
	}
	defer func() {
		if started == nil {
			err = errors.Join(err, os.RemoveAll(folder))
		}
	}()
	for name, content := range map[string]string{"tsconfig.json": project, "fl.check.d.ts": "", "session.d.ts": "", "script.js": "", "script.ts": ""} {
		if err = os.WriteFile(filepath.Join(folder, name), []byte(content), 0o600); err != nil {
			return nil, fmt.Errorf("write the warm checker's folder: %w", err)
		}
	}
	command, err := w.serverCommand(ctx, compiler, folder)
	if err != nil {
		return nil, err
	}
	theirIn, ourIn, err := os.Pipe()
	if err != nil {
		return nil, fmt.Errorf("the warm checker's input: %w", err)
	}
	ourOut, theirOut, err := os.Pipe()
	if err != nil {
		return nil, errors.Join(fmt.Errorf("the warm checker's output: %w", err), theirIn.Close(), ourIn.Close())
	}
	command.Stdin, command.Stdout, command.Stderr = theirIn, theirOut, io.Discard
	runtime.LockOSThread() // Pdeathsig follows the thread that started the child
	failed := command.Start()
	runtime.UnlockOSThread()
	err = errors.Join(theirIn.Close(), theirOut.Close())
	if failed != nil {
		return nil, errors.Join(fmt.Errorf("start the warm checker: %w", failed), err, ourIn.Close(), ourOut.Close())
	}
	s := &server{command: command, in: ourIn, out: bufio.NewReaderSize(ourOut, 64<<10), exited: make(chan struct{}),
		texts: map[string]string{}, folder: folder, release: release}
	go func() {
		_ = command.Wait() // its status says nothing a failed request does not
		_ = ourOut.Close()
		close(s.exited)
	}()
	if err == nil {
		err = s.begin(ctx)
	}
	if err != nil {
		return nil, errors.Join(err, s.end())
	}
	return s, nil
}

// serverCommand is the warm checker's command line: the cold check's jail, as a language server, in a scope with the server's
// limits. The checker outlives the check that starts it: its own end is Close, the idle timer or a failed check.
func (w *Warm) serverCommand(ctx context.Context, compiler *os.File, folder string) (*exec.Cmd, error) {
	return w.Cold.command(context.WithoutCancel(ctx), compiler, folder, ServerArgs, serverProperties)
}

func (s *server) uri(name string) string {
	return (&url.URL{Scheme: "file", Path: filepath.Join(s.folder, name)}).String()
}

// begin is the language server's handshake.
func (s *server) begin(ctx context.Context) error {
	folder := (&url.URL{Scheme: "file", Path: s.folder}).String()
	_, err := s.request(ctx, "initialize", map[string]any{"processId": os.Getpid(), "rootUri": folder,
		"workspaceFolders": []map[string]string{{"uri": folder, "name": "check"}},
		"capabilities":     map[string]any{"general": map[string]any{"positionEncodings": []string{"utf-16"}}, "textDocument": map[string]any{"diagnostic": map[string]any{}}}})
	if err != nil {
		return err
	}
	return s.notify("initialized", map[string]any{})
}

// check gives the server what changed of files, then asks for the script's diagnostics: the errors, in the order the
// command-line compiler prints them.
func (s *server) check(ctx context.Context, files map[string]string) ([]finding, error) {
	script := "script.js"
	if _, ts := files["script.ts"]; ts {
		script = "script.ts"
	}
	for _, name := range scriptFiles {
		text := files[name] // "" for the script file of the other language
		if was, open := s.texts[name]; open && was == text {
			continue
		}
		s.version++
		var err error
		if _, open := s.texts[name]; open {
			err = s.notify("textDocument/didChange", map[string]any{"textDocument": map[string]any{"uri": s.uri(name), "version": s.version},
				"contentChanges": []map[string]string{{"text": text}}})
		} else {
			err = s.notify("textDocument/didOpen", map[string]any{"textDocument": map[string]any{"uri": s.uri(name),
				"languageId": language(name), "version": s.version, "text": text}})
		}
		if err != nil {
			return nil, err
		}
		s.texts[name] = text
	}
	answer, err := s.request(ctx, "textDocument/diagnostic", map[string]any{"textDocument": map[string]string{"uri": s.uri(script)}})
	if err != nil {
		return nil, err
	}
	return findings(answer)
}

func language(name string) string {
	if strings.HasSuffix(name, ".js") {
		return "javascript"
	}
	return "typescript"
}

type position struct{ Line, Character int }

type lspDiagnostic struct {
	Message  string
	Code     json.RawMessage
	Range    struct{ Start, End position }
	Severity int
}

// findings are the errors of a diagnostic report, sorted and without repeats as the command-line compiler prints them (by
// start, end, code and message). Its warnings, suggestions and hints (severity 2, 3 and 4) are not errors; a diagnostic with no
// severity, or one this reader does not know, is an error, so a report that leaves the field out never reads as clean.
func findings(answer json.RawMessage) ([]finding, error) {
	var report struct {
		Kind  string
		Items []lspDiagnostic
	}
	if err := json.Unmarshal(answer, &report); err != nil || report.Kind != "full" {
		return nil, fmt.Errorf("%w: not a full diagnostic report (%w)", errUnreadable, err)
	}
	errs := slices.DeleteFunc(report.Items, func(d lspDiagnostic) bool { return d.Severity >= 2 && d.Severity <= 4 })
	codes := make([]int, len(errs))
	for i, d := range errs {
		code, err := strconv.Atoi(strings.Trim(string(d.Code), `"`))
		if err != nil {
			return nil, fmt.Errorf("%w: code %s", errUnreadable, clip(string(d.Code), 20))
		}
		codes[i] = code
	}
	order := make([]int, len(errs))
	for i := range order {
		order[i] = i
	}
	slices.SortStableFunc(order, func(a, b int) int {
		x, y := errs[a], errs[b]
		return cmp.Or(cmp.Compare(x.Range.Start.Line, y.Range.Start.Line), cmp.Compare(x.Range.Start.Character, y.Range.Start.Character),
			cmp.Compare(x.Range.End.Line, y.Range.End.Line), cmp.Compare(x.Range.End.Character, y.Range.End.Character),
			cmp.Compare(codes[a], codes[b]), strings.Compare(x.Message, y.Message))
	})
	var found []finding
	for i, at := range order {
		d := errs[at]
		if i > 0 {
			if last := errs[order[i-1]]; last.Range == d.Range && codes[order[i-1]] == codes[at] && last.Message == d.Message {
				continue
			}
		}
		var chain []string
		for line := range strings.SplitSeq(d.Message, "\n") {
			if line = strings.TrimSpace(line); line != "" {
				chain = append(chain, line)
			}
		}
		found = append(found, finding{line: d.Range.Start.Line + 1, column: d.Range.Start.Character + 1, code: codes[at], chain: chain})
	}
	return found, nil
}

func (s *server) notify(method string, params any) error {
	return s.send(map[string]any{"jsonrpc": "2.0", "method": method, "params": params})
}

// request asks the server and reads until its answer, answering what the server asks meanwhile. A request past ctx ends the
// server, which ends the read.
func (s *server) request(ctx context.Context, method string, params any) (json.RawMessage, error) {
	s.next++
	id := s.next
	stop := context.AfterFunc(ctx, s.kill)
	defer stop()
	if err := s.send(map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": params}); err != nil {
		return nil, s.why(ctx, err)
	}
	for {
		var message struct {
			ID     json.RawMessage `json:"id"`
			Method string          `json:"method"`
			Params json.RawMessage `json:"params"`
			Result json.RawMessage `json:"result"`
			Error  json.RawMessage `json:"error"`
		}
		frame, err := s.read()
		if err == nil {
			err = json.Unmarshal(frame, &message)
		}
		if err != nil {
			return nil, s.why(ctx, err)
		}
		switch {
		case message.Method != "" && message.ID != nil: // the server asks: nothing is configured, nothing is registered
			var result any
			if message.Method == "workspace/configuration" {
				var asked struct{ Items []json.RawMessage }
				_ = json.Unmarshal(message.Params, &asked) // a malformed ask is answered with nothing
				result = make([]any, len(asked.Items))
			}
			if err = s.send(map[string]any{"jsonrpc": "2.0", "id": message.ID, "result": result}); err != nil {
				return nil, s.why(ctx, err)
			}
		case message.Method != "": // a notification: logs, progress
		case string(message.ID) != strconv.Itoa(id):
			return nil, fmt.Errorf("%w: an answer to %s", errServer, clip(string(message.ID), 20))
		case message.Error != nil:
			return nil, fmt.Errorf("%w: %s: %s", errServer, method, clip(string(message.Error), 150))
		default:
			return message.Result, nil
		}
	}
}

// why is a failed exchange's error: the check's time ran out, or the server failed.
func (s *server) why(ctx context.Context, err error) error {
	if ctx.Err() != nil {
		return fmt.Errorf("the warm checker ran past %s: %w", Wall, ctx.Err())
	}
	return fmt.Errorf("%w: %w", errServer, err)
}

func (s *server) send(message any) error {
	body, err := json.Marshal(message)
	if err != nil {
		return err
	}
	_, err = s.in.Write(append([]byte("Content-Length: "+strconv.Itoa(len(body))+"\r\n\r\n"), body...))
	return err
}

// read is one framed message.
func (s *server) read() ([]byte, error) {
	length := -1
	for lines := 0; ; lines++ {
		line, err := s.out.ReadSlice('\n')
		if err != nil {
			return nil, err
		}
		if lines > 8 {
			return nil, errLoud
		}
		line = bytes.TrimRight(line, "\r\n")
		if len(line) == 0 {
			break
		}
		if name, value, ok := bytes.Cut(line, []byte(":")); ok && strings.EqualFold(string(name), "Content-Length") {
			if length, err = strconv.Atoi(string(bytes.TrimSpace(value))); err != nil {
				return nil, fmt.Errorf("%w: %w", errUnreadable, err)
			}
		}
	}
	if length < 0 || length > maxFrame {
		return nil, errLoud
	}
	frame := make([]byte, length)
	_, err := io.ReadFull(s.out, frame)
	return frame, err
}

func (s *server) kill() {
	_ = syscall.Kill(-s.command.Process.Pid, syscall.SIGKILL) // the group: the scope's front and the compiler; gone already is fine
}

// end kills the server, waits for it and removes its folder.
func (s *server) end() error {
	s.kill()
	err := s.in.Close()
	select {
	case <-s.exited:
	case <-time.After(2 * time.Second):
		err = errors.Join(err, errKilled)
	}
	if s.release != nil {
		s.release() // after the wait: a checker that outlived it was killed with its process group
	}
	return errors.Join(err, os.RemoveAll(s.folder))
}
