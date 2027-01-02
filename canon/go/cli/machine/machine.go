// Package machine runs what an agent cannot do from a script on the box: carry its Metro and its backends to the device (`rn
// up`, `forward`), and add a build from its own folders (`app add`, app.go). They act on the machine the agent runs on, so the
// front the agent started runs them, as the CLI does, from the MCP tools rn, net and app. Every argument is checked here before a command line is built; the command is
// this front's own (the same words a person types), run with the context's configuration and nothing of the caller's
// FROSTLINE_* environment.
package machine

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/mcp"
	"frostline/cli/lforward"
	"frostline/cli/remote"
	"frostline/codemode"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	agentsession "frostline/session"
)

const (
	callTimeout = 3 * time.Minute // rn up waits for the app to be ready
	waitDelay   = 2 * time.Second // a daemon that keeps the pipe open does not hold the answer
	maxOutput   = 256 << 10
	maxForwards = 7
)

var (
	appRE    = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9 ._()@+&-]{0,127}$`)
	labelRE  = lazyre.New(`^[^\x00-\x1f\x7f]{1,200}$`)
	deviceRE = lazyre.New(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`)
)

// Runner runs the machine tools for one MCP session in one context. The tools act on the session's own device: the one the
// session was given (--device, or the context's), or the one the box names in its first answer, never the context's default
// device, which is the person's own. What the agent starts here (forwards, an RN session) it ends when the session ends, and
// only what is still the agent's own: a forward or RN session the person put in its place is left (see End).
type Runner struct {
	life       context.Context // ends when the session does: a call still running is asked to stop
	started    map[string]*started
	claimed    map[string]bool // the session devices the box has recorded as the person's
	stop       context.CancelFunc
	folders    *codemode.Folders // the folders the app tool reads builds from
	Executable string            // this front
	Context    string            // the context the MCP session runs in
	ConfigDir  string            // its configuration folder
	device     string
	session    string
	Environ    []string // the caller's environment (nil: os.Environ)
	calls      sync.WaitGroup
	mu         sync.Mutex
	adds       int // app adds this session ran (maxAdds)
	ending     bool
}

// started is what the agent began on one device and has not ended. Each is known by what the front answered when it began,
// so the end of the session can tell the agent's own from one the person started in its place.
type started struct {
	rn       string // the pid of the keeper of the agent's RN session ("" none)
	forwards []ownForward
	left     bool // an `rn up` cut short by the end of the session may have left the device up
}

// ownForward is a forward the agent started: its port, the daemon's pid and the time it started (as the front printed them).
type ownForward struct{ port, pid, since string }

// New is the runner of a session in a context: this front's own executable (the running one when executable is empty), its
// context and configuration folder. device is the session's device when the session was given one ("" until Learn); folders are
// the folders the app tool may add builds from (nil: none, so every add is refused).
func New(executable string, rc *remote.Resolved, configDir func() (string, error), device string, folders *codemode.Folders) *Runner {
	if executable == "" {
		executable, _ = os.Executable()
	}
	dir, _ := configDir()
	return &Runner{Executable: executable, Context: rc.Name, ConfigDir: dir, device: device, folders: folders}
}

// Server is the MCP server of an agent session through a context: its machine tools run here, and execute({file}) reads its
// check files by the same folders as the app tool.
func (r *Runner) Server(surface *codemode.Surface) *mcp.Server {
	return &mcp.Server{Surface: surface, Machine: r.Call, Folders: r.folders}
}

// Learn takes the session and the device the box named in its first answer. A device the session was given stays.
func (r *Runner) Learn(id, device string) {
	if !deviceRE.MatchString(device) {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.session = id
	if r.device == "" {
		r.device = device
	}
}

// Observe reads one line the box sent the agent. The first answer to initialize carries the session's device in its
// instructions; nothing else is read for it, so text a script prints cannot name a device.
func (r *Runner) Observe(line []byte) {
	r.mu.Lock()
	known := r.session != ""
	r.mu.Unlock()
	if known || !bytes.Contains(line, []byte(`"instructions"`)) {
		return
	}
	var answer struct {
		Result struct {
			Instructions string `json:"instructions"`
		} `json:"result"`
	}
	if json.Unmarshal(line, &answer) != nil {
		return
	}
	if id, device, found := agentsession.ParseDeviceNote(answer.Result.Instructions); found {
		r.Learn(string(id), device)
	}
}

// Refusal is an argument the tool does not take; its text is shown to the agent.
type Refusal struct {
	Message string
	Next    nextstep.Step
}

func (r *Refusal) Error() string { return r.Message }

func refuse(next nextstep.Step, format string, args ...any) *Refusal {
	return &Refusal{Message: fmt.Sprintf(format, args...), Next: next}
}

// arguments is the next step of an argument the tool does not know: the agent's own search tool has them, and no command does.
func arguments() nextstep.Step { return nextstep.Words("the search tool names this tool's arguments") }

// onBox is a command on the session's box: the agent's session is there, and the context this machine uses by itself can be another.
func onBox(box string, words ...string) nextstep.Step {
	return nextstep.Frostline(append([]string{"--context", box}, words...)...)
}

// Call runs one machine tool and answers its record: the command's own JSON, or ok:false with the reason.
func (r *Runner) Call(ctx context.Context, name string, raw json.RawMessage) *codemode.Record {
	args := map[string]any{}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&args); err != nil || args == nil {
		return failure("usage", name+" takes an object of arguments", arguments())
	}
	if name == codemode.ToolApp {
		return r.callApp(ctx, args) // no device: an add is the person's registry, not a device's
	}
	argv, device, refusal := argvOf(r.Context, name, args)
	if refusal != nil {
		return failure("usage", refusal.Message, refusal.Next)
	}
	r.mu.Lock()
	if r.ending {
		r.mu.Unlock()
		return failure("cli", "this session has ended; "+name+" ran nothing", nextstep.Step{})
	}
	session := r.session
	if device == "" {
		device = r.device
	}
	if device == "" {
		r.mu.Unlock()
		return failure("usage", name+" acts on this session's device, which the box has not named yet; it names it in its first answer",
			onBox(r.Context, "device", "list").Hint("it lists your devices: call "+name+" again after the session has started, or pass one as device"))
	}
	r.calls.Add(1)
	life := r.lifeLocked()
	r.mu.Unlock()
	defer r.calls.Done()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	defer context.AfterFunc(life, cancel)() //nolint:contextcheck // the session's own lifetime, not the call's: its end asks a call still running to stop
	if refused := r.claimOwn(ctx, name, args, device, session); refused != nil {
		return refused
	}
	record := r.run(ctx, device, argv)
	r.settle(name, args, device, record)
	return record
}

// claimOwn makes the session's own fresh device the person's before the first thing the box arms only for an owner: a forward (an
// `rn up` starts one) on a device nobody has started. A session's device (a-ID) is owned after its first `up`; this is the box's
// `claim`, which records the same ownership without starting the device. It is asked for exactly the session's own device, once;
// a device the session was given by name (--device, or a context's) is the person's already and is never claimed here. The box
// refuses a device another account owns, and that refusal is the answer to the call.
func (r *Runner) claimOwn(ctx context.Context, name string, args map[string]any, device, session string) *codemode.Record {
	action, _ := args["action"].(string)
	arms := name == codemode.ToolRN && action == "up" || name == codemode.ToolNet && action == "forward" && args["end"] != true
	if session == "" || device != agentsession.DeviceOf(agentsession.ID(session)) || !arms {
		return nil
	}
	r.mu.Lock()
	done := r.claimed[device]
	r.mu.Unlock()
	if done {
		return nil
	}
	answer := r.run(ctx, device, []string{"device", "claim", session, "--json"})
	if !answer.IsTrue("ok") {
		if !answer.Has("next") && !answer.Has("hint") {
			sayNext(answer, onBox(r.Context, "device", "list").Hint("a session's device is yours when nobody else has claimed it"))
		}
		return answer
	}
	r.mu.Lock()
	if r.claimed == nil {
		r.claimed = map[string]bool{}
	}
	r.claimed[device] = true
	r.mu.Unlock()
	return nil
}

// lifeLocked is the context that ends with the session (mu held).
func (r *Runner) lifeLocked() context.Context {
	if r.life == nil {
		r.life, r.stop = context.WithCancel(context.Background())
	}
	return r.life
}

// run runs this front with the context and device words first (no device word for a call that acts on no device: an app add)
// and none of the caller's FROSTLINE_* variables.
func (r *Runner) run(ctx context.Context, device string, argv []string) *codemode.Record {
	timeout := callTimeout
	if len(argv) > 1 && argv[0] == "app" && argv[1] == "add" {
		timeout = addTimeout
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	words := argv
	if device != "" {
		words = append([]string{"--device", device}, argv...)
	}
	call := append([]string{"--context", r.Context}, words...)
	cmd := exec.CommandContext(ctx, r.Executable, call...)                   // #nosec G204 -- this front, with words Argv checked
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) } // as a person's Ctrl-C: rn up ends what it started
	environ := r.Environ
	if environ == nil {
		environ = os.Environ()
	}
	cmd.Env = append(slices.DeleteFunc(slices.Clone(environ), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }),
		"FROSTLINE_CONFIG="+r.ConfigDir, codemode.FoldersEnv+"="+codemode.FoldersOf(r.folders)) // an add reads only inside them
	var out, errText cappedBuffer
	cmd.Stdout, cmd.Stderr, cmd.WaitDelay = &out, &errText, waitDelay
	runErr := cmd.Run()
	if errors.Is(runErr, exec.ErrWaitDelay) {
		runErr = nil // the command ended; a daemon it started still holds the pipe, and its output is not the answer
	}
	if runErr != nil && ctx.Err() != nil && cmd.ProcessState != nil && cmd.ProcessState.Success() {
		runErr = nil // it was asked to stop and finished anyway: what it answered is true
	}
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	record, parseErr := codemode.ParseRecord(lines[len(lines)-1])
	if parseErr == nil && record.IsObject() {
		if runErr != nil {
			record.SetBool("ok", false)
		}
		return record
	}
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return failure("timeout", argv[0]+" did not finish in "+timeout.String(), onBox(r.Context, words...).Hint("run it yourself to watch it"))
	}
	if ctx.Err() != nil {
		return failure("cli", "the session ended before "+argv[0]+" finished", nextstep.Step{})
	}
	text := strings.TrimSpace(errText.String())
	if text == "" {
		text = fmt.Sprintf("frostline %s printed no result (%v)", argv[0], runErr)
	}
	return failure("cli", clip(text, 400), nextstep.Help(argv[0]))
}

// settle remembers what an answered call began or ended on a device: the agent's forwards and its RN session, each by the
// identity the front answered with (a forward's daemon pid and start time, an RN session's keeper pid). A call whose answer does
// not carry its identity cannot be proven the agent's later, so it is not kept. An `rn up` that was still running when the
// session ended and did not say that it started nothing may have left the device up.
func (r *Runner) settle(name string, args map[string]any, device string, record *codemode.Record) {
	r.mu.Lock()
	defer r.mu.Unlock()
	action, _ := args["action"].(string)
	mine := func() *started { // what the agent has on this device, made when there is a first thing
		if r.started == nil {
			r.started = map[string]*started{}
		}
		if r.started[device] == nil {
			r.started[device] = &started{}
		}
		return r.started[device]
	}
	if !record.IsTrue("ok") {
		if name == codemode.ToolRN && action == "up" && r.life != nil && r.life.Err() != nil && (!record.Has("device_started") || record.IsTrue("device_started")) {
			mine().left = true
		}
		return
	}
	portText := ""
	if n, refusal := port(args["port"], "port"); refusal == nil {
		portText = strconv.Itoa(n)
	}
	switch {
	case name == codemode.ToolRN && action == "up":
		if pid, found := record.Number("keeper_pid"); found {
			own := mine()
			own.rn, own.left = pid, false
		}
	case name == codemode.ToolRN && action == "down":
		if own := r.started[device]; own != nil {
			own.rn, own.left = "", false
		}
	case name == codemode.ToolNet && action == "forward" && args["end"] != true:
		forward := record.Get("forward")
		pid, havePID := forward.Number("pid")
		since, haveSince := forward.Number("since")
		if own := r.started[device]; own != nil {
			own.forwards = slices.DeleteFunc(own.forwards, func(f ownForward) bool { return f.port == portText })
		}
		if havePID && haveSince {
			own := mine()
			own.forwards = append(own.forwards, ownForward{port: portText, pid: pid, since: since})
		}
	case name == codemode.ToolNet && action == "forward" && args["end"] == true:
		if own := r.started[device]; own != nil {
			own.forwards = slices.DeleteFunc(own.forwards, func(f ownForward) bool { return f.port == portText })
		}
	}
}

// End stops what the agent started and has not ended. A call still running is asked to stop first and waited for, so what it
// was starting is found and ended too; a call that comes after is refused. Then each forward and RN session is ended only if the
// front still reports it as the one the agent started (the daemon's pid and start time, the keeper's pid): a forward or RN
// session the person put in its place on the same device is the person's. The RN session is ended with `rn down` (the only way
// to stop its keeper, which holds until the device goes down). It is the end of the session, so a failure here is not reported
// to anyone; the person's own forwards and the allowlist stay.
func (r *Runner) End(ctx context.Context) {
	r.mu.Lock()
	r.ending = true
	r.lifeLocked()
	r.mu.Unlock()
	r.stop()
	r.calls.Wait()
	r.mu.Lock()
	left := r.started
	r.started = nil
	r.mu.Unlock()
	for device, mine := range left {
		r.endOn(ctx, device, mine)
	}
}

func (r *Runner) endOn(ctx context.Context, device string, mine *started) {
	if len(mine.forwards) > 0 {
		live := r.run(ctx, device, []string{"net", "status", "--json"}).Pop("carried")
		for _, own := range mine.forwards {
			if slices.ContainsFunc(live, own.is) {
				r.run(ctx, device, []string{"net", "forward", own.port, "--end", "--json"})
			}
		}
	}
	down := mine.left
	if mine.rn != "" {
		status := r.run(ctx, device, []string{"rn", "status", "--json"})
		if pid, found := status.Number("keeper_pid"); found && status.IsTrue("ok") && pid == mine.rn {
			down = true
		}
	}
	if down {
		r.run(ctx, device, []string{"rn", "down", "--json"})
	}
}

// is says whether a row of `net status` carried by this machine is this forward: the same port, daemon and start time.
func (f ownForward) is(row *codemode.Record) bool {
	pid, _ := row.Number("pid")
	since, _ := row.Number("since")
	return row.Text("id") == f.port && pid == f.pid && since == f.since
}

func failure(kind, message string, next nextstep.Step) *codemode.Record {
	record := codemode.NewObject()
	record.SetBool("ok", false)
	record.SetString("error", kind)
	record.SetString("message", message)
	sayNext(record, next)
	return record
}

// sayNext writes a next step into an answer. The tools name their device in the step themselves: a call that acts on none has none.
func sayNext(record *codemode.Record, step nextstep.Step) {
	said := step.Said("")
	if said.Next != "" {
		record.SetString("next", said.Next)
	}
	if said.Hint != "" {
		record.SetString("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		record.SetRecord("or", codemode.StringList(said.Or))
	}
}

func clip(text string, limit int) string {
	if len(text) <= limit {
		return text
	}
	return text[:limit]
}

// argvOf checks a tool call and builds the front's command line for it (after the context and device words), and the device the
// call names ("" for the session's).
func argvOf(box, name string, args map[string]any) (argv []string, device string, refusal *Refusal) {
	device, refusal = common(box, args)
	if refusal != nil {
		return nil, "", refusal
	}
	switch name {
	case codemode.ToolRN:
		argv, refusal = rnArgv(box, args)
	case codemode.ToolNet:
		argv, refusal = netArgv(args)
	default:
		return nil, "", refuse(arguments(), "%q is not a machine tool", name)
	}
	if refusal != nil {
		return nil, "", refusal
	}
	return append(argv, "--json"), device, nil
}

func common(box string, args map[string]any) (string, *Refusal) {
	device := ""
	if raw, present := args["device"]; present {
		text, ok := raw.(string)
		if !ok || !deviceRE.MatchString(text) {
			return "", refuse(onBox(box, "device", "list"), "device is the name of a device you own")
		}
		device = text
	}
	return device, nil
}

// known refuses an argument the action does not take, so a typo is not read as the default.
func known(args map[string]any, allowed ...string) *Refusal {
	for key := range args {
		if key != "action" && key != "device" && !slices.Contains(allowed, key) {
			return refuse(arguments(), "%s does not take %q", args["action"], key)
		}
	}
	return nil
}

func text(args map[string]any, key string) (string, bool, *Refusal) {
	raw, present := args[key]
	if !present {
		return "", false, nil
	}
	value, ok := raw.(string)
	if !ok {
		return "", true, refuse(arguments(), "%s is a string", key)
	}
	return value, true, nil
}

func port(raw any, what string) (int, *Refusal) {
	var n int
	switch v := raw.(type) {
	case float64:
		n = int(v)
		if float64(n) != v {
			return 0, refuse(arguments(), "%s is a port number from 1 to 65535", what)
		}
	case int:
		n = v
	default:
		if number, ok := raw.(interface{ String() string }); ok { // json.Number
			parsed, err := strconv.Atoi(number.String())
			if err != nil {
				return 0, refuse(arguments(), "%s is a port number from 1 to 65535", what)
			}
			n = parsed
			break
		}
		return 0, refuse(arguments(), "%s is a port number from 1 to 65535", what)
	}
	if n < 1 || n > 65535 {
		return 0, refuse(arguments(), "%s is a port number from 1 to 65535", what)
	}
	return n, nil
}

// runningMetro is cli/rn's RunningMetroFlag.
const runningMetro = "--running-metro"

func rnArgv(box string, args map[string]any) ([]string, *Refusal) {
	action, _ := args["action"].(string)
	switch action {
	case "down", "status", "reload", "devmenu":
		if r := known(args); r != nil {
			return nil, r
		}
		return []string{"rn", action}, nil
	case "renders":
		if r := known(args, "text"); r != nil {
			return nil, r
		}
		word, given, r := text(args, "text")
		switch {
		case r != nil:
			return nil, r
		case !given:
			return []string{"rn", action}, nil
		case word != "start" && word != "stop":
			return nil, refuse(arguments(), `text is "start" or "stop"; without it: what was counted so far`)
		}
		return []string{"rn", action, word}, nil
	case "tree":
		if r := known(args, "text"); r != nil {
			return nil, r
		}
		thing, given, r := text(args, "text")
		switch {
		case r != nil:
			return nil, r
		case !given:
			return []string{"rn", action}, nil
		case !labelRE.MatchString(thing) || strings.HasPrefix(thing, "--"):
			return nil, refuse(arguments(), "text is what the screen shows of one thing, up to 200 characters")
		}
		return []string{"rn", action, thing}, nil
	case "up":
	default:
		return nil, refuse(arguments(), `rn action is up, down, status, reload, devmenu, tree or renders`)
	}
	if r := known(args, "app", "port", "forward", "waitFor"); r != nil {
		return nil, r
	}
	// an agent that may write files here but has no shell must not get one through this tool: it opens what runs, it starts nothing
	argv := []string{"rn", "up", runningMetro}
	if app, given, r := text(args, "app"); r != nil || given {
		if r != nil {
			return nil, r
		}
		if !appRE.MatchString(app) {
			return nil, refuse(onBox(box, "app", "list"), "app is the name of an added app")
		}
		argv = append(argv, app)
	}
	if raw, given := args["port"]; given {
		n, r := port(raw, "port")
		if r != nil {
			return nil, r
		}
		argv = append(argv, "--port", strconv.Itoa(n))
	}
	if raw, given := args["forward"]; given {
		list, ok := raw.([]any)
		if !ok || len(list) > maxForwards {
			return nil, refuse(arguments(), "forward is a list of up to %d ports", maxForwards)
		}
		for _, item := range list {
			n, r := port(item, "a forward port")
			if r != nil {
				return nil, r
			}
			argv = append(argv, "--forward", strconv.Itoa(n))
		}
	}
	if label, given, r := text(args, "waitFor"); r != nil || given {
		if r != nil {
			return nil, r
		}
		if !labelRE.MatchString(label) {
			return nil, refuse(arguments(), "waitFor is the label to wait for, up to 200 characters")
		}
		argv = append(argv, "--wait-for", label)
	}
	return argv, nil
}

// loopback checks a target on this machine's own loopback: the only place a forward carries a connection to.
func loopback(target string) (string, *Refusal) {
	clean, err := lforward.ParseTarget(target)
	if err != nil {
		return "", refuse(arguments(), "a target is localhost:PORT, 127.0.0.1:PORT or [::1]:PORT")
	}
	if !lforward.Loopback(clean) {
		return "", refuse(nextstep.Words("net forward with --to carries the device to another machine, when you run it in your terminal"),
			"%s is not on this machine's own loopback: a forward carries the device to a backend you run here", target)
	}
	return clean, nil
}

func netArgv(args map[string]any) ([]string, *Refusal) {
	action, _ := args["action"].(string)
	switch action {
	case "status":
		if r := known(args); r != nil {
			return nil, r
		}
		return []string{"net", "status"}, nil
	case "forward":
		if r := known(args, "port", "to", "end"); r != nil {
			return nil, r
		}
		n, r := port(args["port"], "port")
		if r != nil {
			return nil, r
		}
		argv := []string{"net", "forward", strconv.Itoa(n)}
		if to, given, r := text(args, "to"); r != nil || given {
			if r != nil {
				return nil, r
			}
			clean, r := loopback(to)
			if r != nil {
				return nil, r
			}
			argv = append(argv, "--to", clean)
		}
		if end, given := args["end"]; given {
			ended, isBool := end.(bool)
			if !isBool {
				return nil, refuse(arguments(), "end is true or false")
			}
			if ended {
				argv = append(argv, "--end")
			}
		}
		return argv, nil
	}
	return nil, refuse(arguments(), "net action is forward or status")
}

// cappedBuffer keeps the first maxOutput bytes of what a command prints.
type cappedBuffer struct{ bytes.Buffer }

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if room := maxOutput - b.Len(); room > 0 {
		b.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}
