// Package machine runs the two things an agent cannot do from a script on the box: carry its Metro and its backends to the
// device (`rn up`, `forward`). They act on the machine the agent runs on, so the front the agent started runs them, as the
// CLI does, from the MCP tools rn and forward. Every argument is checked here before a command line is built; the command is
// this front's own (the same words a person types), run with the context's configuration and nothing of the caller's
// FROSTLINE_* environment.
package machine

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/cli/codemode"
	"frostline/cli/lforward"
	"frostline/cli/remote"
	agentsession "frostline/cli/session"
)

const (
	callTimeout = 3 * time.Minute // rn up waits for the app to be ready
	waitDelay   = 2 * time.Second // a daemon that keeps the pipe open does not hold the answer
	maxOutput   = 256 << 10
	maxForwards = 7
)

var (
	appRE    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9 ._()@+&-]{0,127}$`)
	labelRE  = regexp.MustCompile(`^[^\x00-\x1f\x7f]{1,200}$`)
	deviceRE = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`)
)

// Runner runs the machine tools for one MCP session in one context. The tools act on the session's own device: the one the
// session was given (--device, or the context's), or the one the box names in its first answer, never the context's default
// device, which is the person's own. What the agent starts here (forwards, an RN session) it ends when the session ends.
type Runner struct {
	started    map[string]*started
	Executable string // this front
	Context    string // the context the MCP session runs in
	ConfigDir  string // its configuration folder
	device     string
	session    string
	Environ    []string // the caller's environment (nil: os.Environ)
	mu         sync.Mutex
}

// started is what the agent began on one device and has not ended.
type started struct {
	forwards []string // forward ports
	rn       bool
}

// New is the runner of a session in a context: this front's own executable (the running one when executable is empty), its
// context and configuration folder. device is the session's device when the session was given one ("" until Learn).
func New(executable string, rc *remote.Resolved, configDir func() (string, error), device string) *Runner {
	if executable == "" {
		executable, _ = os.Executable()
	}
	dir, _ := configDir()
	return &Runner{Executable: executable, Context: rc.Name, ConfigDir: dir, device: device}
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
type Refusal struct{ Message, Next string }

func (r *Refusal) Error() string { return r.Message }

func refuse(next, format string, args ...any) *Refusal {
	return &Refusal{Message: fmt.Sprintf(format, args...), Next: next}
}

// Call runs one machine tool and answers its record: the command's own JSON, or ok:false with the reason.
func (r *Runner) Call(ctx context.Context, name string, raw json.RawMessage) *codemode.Record {
	args := map[string]any{}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&args); err != nil || args == nil {
		return failure("usage", name+" takes an object of arguments", "search")
	}
	argv, device, refusal := argvOf(name, args)
	if refusal != nil {
		return failure("usage", refusal.Message, refusal.Next)
	}
	r.mu.Lock()
	session := r.session
	if device == "" {
		device = r.device
	}
	r.mu.Unlock()
	if device == "" {
		return failure("usage", name+" acts on this session's device, which the box has not named yet; it names it in its first answer",
			"call "+name+" again after the session has started, or pass device (frostline devices lists yours)")
	}
	var environ []string
	if name == codemode.ToolForward && args["action"] == "allow" {
		environ = []string{lforward.AddedByEnv + "=" + lforward.SourceAgent + ":" + session} // the entry is the agent's, and says so
	}
	record := r.run(ctx, device, argv, environ)
	if record.IsTrue("ok") {
		r.track(name, args, device)
	}
	return record
}

// run runs this front with the context and device words first and none of the caller's FROSTLINE_* variables.
func (r *Runner) run(ctx context.Context, device string, argv, extraEnv []string) *codemode.Record {
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	front := []string{"--context", r.Context, "--device", device}
	cmd := exec.CommandContext(ctx, r.Executable, append(front, argv...)...) // #nosec G204 -- this front, with words Argv checked
	environ := r.Environ
	if environ == nil {
		environ = os.Environ()
	}
	cmd.Env = append(append(slices.DeleteFunc(slices.Clone(environ), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }),
		"FROSTLINE_CONFIG="+r.ConfigDir), extraEnv...)
	var out, errText cappedBuffer
	cmd.Stdout, cmd.Stderr, cmd.WaitDelay = &out, &errText, waitDelay
	runErr := cmd.Run()
	if errors.Is(runErr, exec.ErrWaitDelay) {
		runErr = nil // the command ended; a daemon it started still holds the pipe, and its output is not the answer
	}
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	record, parseErr := codemode.ParseRecord(lines[len(lines)-1])
	if parseErr == nil && record.IsObject() {
		if runErr != nil {
			record.SetBool("ok", false)
		}
		return record
	}
	if ctx.Err() != nil {
		return failure("timeout", argv[0]+" did not finish in "+callTimeout.String(), "frostline "+strings.Join(argv, " ")+"   (run it yourself to watch it)")
	}
	text := strings.TrimSpace(errText.String())
	if text == "" {
		text = fmt.Sprintf("frostline %s printed no result (%v)", argv[0], runErr)
	}
	return failure("cli", clip(text, 400), "frostline help "+argv[0])
}

// track remembers what an answered call began or ended on a device: the agent's forwards and its RN session.
func (r *Runner) track(name string, args map[string]any, device string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.started == nil {
		r.started = map[string]*started{}
	}
	mine := r.started[device]
	if mine == nil {
		mine = &started{}
		r.started[device] = mine
	}
	action, _ := args["action"].(string)
	switch {
	case name == codemode.ToolRN && action == "up":
		mine.rn = true
	case name == codemode.ToolRN && action == "down":
		mine.rn = false
	case name == codemode.ToolForward && action == "start":
		n, _ := port(args["port"], "port")
		mine.forwards = append(slices.DeleteFunc(mine.forwards, func(p string) bool { return p == strconv.Itoa(n) }), strconv.Itoa(n))
	case name == codemode.ToolForward && action == "rm":
		n, _ := port(args["port"], "port")
		mine.forwards = slices.DeleteFunc(mine.forwards, func(p string) bool { return p == strconv.Itoa(n) })
	}
}

// End stops what the agent started and has not ended: its forwards, and its RN session (which only the device going down ends,
// as `rn down` does). It is the end of the session, so a failure here is not reported to anyone; the person's own forwards
// and the allowlist stay.
func (r *Runner) End(ctx context.Context) {
	r.mu.Lock()
	left := r.started
	r.started = nil
	r.mu.Unlock()
	for device, mine := range left {
		for _, p := range mine.forwards {
			r.run(ctx, device, []string{"forward", "rm", p, "--json"}, nil)
		}
		if mine.rn {
			r.run(ctx, device, []string{"rn", "down", "--json"}, nil)
		}
	}
}

func failure(kind, message, next string) *codemode.Record {
	record := codemode.NewObject()
	record.SetBool("ok", false)
	record.SetString("error", kind)
	record.SetString("message", message)
	if next != "" {
		record.SetString("next", next)
	}
	return record
}

func clip(text string, limit int) string {
	if len(text) <= limit {
		return text
	}
	return text[:limit]
}

// argvOf checks a tool call and builds the front's command line for it (after the context and device words), and the device the
// call names ("" for the session's).
func argvOf(name string, args map[string]any) (argv []string, device string, refusal *Refusal) {
	device, refusal = common(args)
	if refusal != nil {
		return nil, "", refusal
	}
	switch name {
	case codemode.ToolRN:
		argv, refusal = rnArgv(args)
	case codemode.ToolForward:
		argv, refusal = forwardArgv(args)
	default:
		return nil, "", refuse("search", "%q is not a machine tool", name)
	}
	if refusal != nil {
		return nil, "", refusal
	}
	return append(argv, "--json"), device, nil
}

func common(args map[string]any) (string, *Refusal) {
	device := ""
	if raw, present := args["device"]; present {
		text, ok := raw.(string)
		if !ok || !deviceRE.MatchString(text) {
			return "", refuse("frostline devices", "device is the name of a device you own")
		}
		device = text
	}
	return device, nil
}

// known refuses an argument the action does not take, so a typo is not read as the default.
func known(args map[string]any, allowed ...string) *Refusal {
	for key := range args {
		if key != "action" && key != "device" && !slices.Contains(allowed, key) {
			return refuse("search", "%s does not take %q", args["action"], key)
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
		return "", true, refuse("search", "%s is a string", key)
	}
	return value, true, nil
}

func port(raw any, what string) (int, *Refusal) {
	var n int
	switch v := raw.(type) {
	case float64:
		n = int(v)
		if float64(n) != v {
			return 0, refuse("search", "%s is a port number from 1 to 65535", what)
		}
	case int:
		n = v
	default:
		if number, ok := raw.(interface{ String() string }); ok { // json.Number
			parsed, err := strconv.Atoi(number.String())
			if err != nil {
				return 0, refuse("search", "%s is a port number from 1 to 65535", what)
			}
			n = parsed
			break
		}
		return 0, refuse("search", "%s is a port number from 1 to 65535", what)
	}
	if n < 1 || n > 65535 {
		return 0, refuse("search", "%s is a port number from 1 to 65535", what)
	}
	return n, nil
}

func rnArgv(args map[string]any) ([]string, *Refusal) {
	action, _ := args["action"].(string)
	switch action {
	case "down", "status", "reload":
		if r := known(args); r != nil {
			return nil, r
		}
		return []string{"rn", action}, nil
	case "up":
	default:
		return nil, refuse("search", `rn action is up, down, status or reload`)
	}
	if r := known(args, "app", "port", "forward", "waitFor"); r != nil {
		return nil, r
	}
	argv := []string{"rn", "up"}
	if app, given, r := text(args, "app"); r != nil || given {
		if r != nil {
			return nil, r
		}
		if !appRE.MatchString(app) {
			return nil, refuse("frostline apps", "app is the name of an added app")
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
			return nil, refuse("search", "forward is a list of up to %d ports", maxForwards)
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
			return nil, refuse("search", "waitFor is the label to wait for, up to 200 characters")
		}
		argv = append(argv, "--wait-for", label)
	}
	return argv, nil
}

// loopback checks a target on this machine's own loopback: the one thing an agent may put on the forward allowlist, which is
// the person's to widen.
func loopback(target string) (string, *Refusal) {
	i := strings.LastIndex(target, ":")
	if i < 1 {
		return "", refuse("frostline forward allow HOST:PORT   (in your terminal)", "a target is localhost:PORT, 127.0.0.1:PORT or [::1]:PORT")
	}
	host := strings.ToLower(strings.Trim(target[:i], "[]"))
	n, err := strconv.Atoi(target[i+1:])
	if err != nil || n < 1 || n > 65535 {
		return "", refuse("search", "a target port is a number from 1 to 65535")
	}
	if address, perr := netip.ParseAddr(host); host != "localhost" && (perr != nil || !address.IsLoopback()) {
		return "", refuse("frostline forward allow "+target+"   (in your terminal: this machine's allowlist is yours to widen)",
			"%s is not on this machine's own loopback, so only you can allow it", target)
	}
	if strings.Contains(target[:i], ":") {
		return "[" + host + "]:" + strconv.Itoa(n), nil
	}
	return host + ":" + strconv.Itoa(n), nil
}

func forwardArgv(args map[string]any) ([]string, *Refusal) {
	action, _ := args["action"].(string)
	switch action {
	case "address", "status":
		if r := known(args); r != nil {
			return nil, r
		}
		return []string{"forward", action}, nil
	case "allow":
		if r := known(args, "target"); r != nil {
			return nil, r
		}
		target, given, r := text(args, "target")
		if r != nil || !given {
			return nil, refuse("search", "allow needs target: localhost:PORT")
		}
		clean, r := loopback(target)
		if r != nil {
			return nil, r
		}
		return []string{"forward", "allow", clean}, nil
	case "start":
		if r := known(args, "port", "to"); r != nil {
			return nil, r
		}
		n, r := port(args["port"], "port")
		if r != nil {
			return nil, r
		}
		argv := []string{"forward", strconv.Itoa(n)}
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
		return argv, nil
	case "rm":
		if r := known(args, "port"); r != nil {
			return nil, r
		}
		n, r := port(args["port"], "port")
		if r != nil {
			return nil, r
		}
		return []string{"forward", "rm", strconv.Itoa(n)}, nil
	}
	return nil, refuse("search", "forward action is address, status, allow, start or rm")
}

// cappedBuffer keeps the first maxOutput bytes of what a command prints.
type cappedBuffer struct{ bytes.Buffer }

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if room := maxOutput - b.Len(); room > 0 {
		b.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}
