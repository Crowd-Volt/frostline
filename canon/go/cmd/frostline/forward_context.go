package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/cli/lforward"
	"frostline/cli/remote"
	"frostline/render"
)

// forwardDaemonCommand is the hidden command the detached laptop daemon of one forward runs as; its one argument is the JSON of
// forwardDaemonSpec. The daemon speaks to the box through this same front (`--context C forward agent ...`), so the box sees an
// ordinary tokened call, and a revoked token stops it.
const forwardDaemonCommand = "_forward-daemon"

const forwardUsage = `frostline forward [NAME:]PORT [--to HOST:PORT] [--localhost]   the device reaches [NAME:]PORT; each connection goes from this machine to HOST:PORT
                                                 (--localhost: and the running app's own localhost:PORT)
frostline forward allow HOST:PORT...            the targets this machine may carry connections to (nothing is allowed until you say so)
frostline forward disallow HOST:PORT...         take targets off the list
frostline forward status                        the forwards this machine carries
frostline forward rm PORT | --all               end one forward, or all of them
frostline forward ls                            what the box says about the forwards (runs on the box)`

// forwardOwnWords are the forward words this machine answers itself; ls, address, ended and agent are the box's.
func forwardOwnWords(words []string) bool {
	if len(words) < 2 {
		return true
	}
	switch words[1] {
	case "ls", "address", "ended", "agent":
		return false
	}
	return true
}

type forwardDaemonSpec struct {
	Context string        `json:"context"`
	Device  string        `json:"device"`
	Config  string        `json:"config"`
	Spec    lforward.Spec `json:"spec"`
}

// forwardThroughContext answers the forward words that belong to this machine for a remote context: starting a forward, its
// allowlist, its status and its end. It reports false for the words the box answers (ls, address, ended, agent).
func (app *frontend) forwardThroughContext(ctx context.Context, words []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) (int, bool) {
	if !forwardOwnWords(words) {
		return 0, false
	}
	fail := func(kind render.ClientErrorKind, message, next string, code int) (int, bool) {
		return writeCommandError(app.stdout, app.stderr, "forward", jsonMode, kind, message, next, code), true
	}
	if len(words) < 2 || words[1] == "--help" || words[1] == "-h" || words[1] == "help" {
		_, _ = fmt.Fprintln(app.stdout, forwardUsage)
		if len(words) < 2 {
			return 2, true
		}
		return 0, true
	}
	if !lforward.NameRE.MatchString(rc.Name) || (device != "" && !lforward.NameRE.MatchString(string(device))) {
		return fail(render.ClientUsage, "a context or device name here is letters, digits, '.', '_' and '-' (at most 64)", "frostline context ls", 2)
	}
	confDir, err := app.configDir()
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	store := lforward.Store{Root: confDir}
	args := words[2:]
	switch words[1] {
	case "status":
		return app.forwardStatus(&store, rc.Name, string(device), jsonMode), true
	case "allow", "disallow":
		if len(args) > 0 && restrictedOrigin(app.lookupEnv) {
			return fail(render.ClientPermission, "forward changes require a direct shell as your Unix account", "frostline forward status", 2)
		}
		return app.forwardAllow(&store, rc.Name, words[1], args, lforward.AddedFrom(app.getenv(lforward.AddedByEnv)), jsonMode), true
	case "rm":
		return app.forwardRemove(&store, rc.Name, string(device), args, jsonMode), true
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "forward changes require a direct shell as your Unix account", "frostline forward status", 2)
	}
	if words[1] == "add" {
		args = words[2:]
	} else {
		args = words[1:]
	}
	spec, perr := lforward.ParseSpec(args)
	if perr != nil {
		return fail(render.ClientUsage, strings.TrimPrefix(perr.Error(), "lforward: usage: "), "frostline forward --help", 2)
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	payload, err := json.Marshal(forwardDaemonSpec{Context: rc.Name, Device: string(device), Config: confDir, Spec: spec})
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	state, failure := lforward.Start(ctx, store, rc.Name, string(device), spec, launchForwardDaemon(executable, string(payload), confDir), lforward.StartTimeout)
	if failure != nil {
		kind := render.ClientUsage
		if failure.Kind == "not-allowed" || failure.Kind == "unauthorized" {
			kind = render.ClientPermission
		}
		return fail(kind, failure.Message, failure.Next, failure.Code)
	}
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "forward", "forward": state},
		fmt.Sprintf("Forwarding %s on the box to %s here. The device reaches it at %s.\n  End it:  frostline forward rm %s\n", lforward.Clean(state.ID), lforward.Clean(state.To), lforward.Clean(state.Reach), lforward.Clean(state.ID))), true
}

func (app *frontend) forwardPrint(jsonMode bool, doc map[string]any, human string) int {
	if jsonMode {
		if err := json.NewEncoder(app.stdout).Encode(doc); err != nil {
			return writeFailure(app.stderr, err)
		}
		return 0
	}
	_, _ = fmt.Fprint(app.stdout, human)
	return 0
}

func (app *frontend) forwardStatus(store *lforward.Store, contextName, device string, jsonMode bool) int {
	rows := store.Rows(contextName, device)
	var human strings.Builder
	if len(rows) == 0 {
		human.WriteString("No forwards from this machine.\n")
	}
	for i := range rows {
		r := &rows[i]
		fmt.Fprintf(&human, "%-6s %-12s %s -> %s   open %d, connections %d, reconnects %d", lforward.Clean(r.ID), lforward.Clean(r.Health), lforward.Clean(r.Reach), lforward.Clean(r.To), r.Open, r.Connections, r.Reconnects)
		if r.LastError != "" {
			fmt.Fprintf(&human, "   %s", lforward.Clean(r.LastError))
		}
		human.WriteString("\n")
	}
	human.WriteString(store.AllowedLine(contextName))
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "forward", "forwards": rows, "allowed": store.Allowed(contextName), "added_by": store.AddedBy(contextName)}, human.String())
}

func (app *frontend) forwardAllow(store *lforward.Store, contextName, word string, args []string, by *lforward.Added, jsonMode bool) int {
	targets := make([]string, 0, len(args))
	for _, arg := range args {
		target, err := lforward.ParseTarget(arg)
		if err != nil {
			return writeCommandError(app.stdout, app.stderr, "forward", jsonMode, render.ClientUsage, strings.TrimPrefix(err.Error(), "lforward: usage: "), "frostline forward --help", 2)
		}
		targets = append(targets, target)
	}
	list := store.Allowed(contextName)
	if len(targets) > 0 {
		var err error
		if word == "allow" {
			list, err = store.AllowAs(contextName, by, targets...)
		} else {
			list, err = store.Disallow(contextName, targets...)
		}
		if err != nil {
			return writeFailure(app.stderr, err)
		}
	}
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "forward", "context": contextName, "allowed": list, "added_by": store.AddedBy(contextName)},
		"Allowed targets for "+lforward.Clean(contextName)+": "+store.Describe(contextName)+"\n")
}

func (app *frontend) forwardRemove(store *lforward.Store, contextName, device string, args []string, jsonMode bool) int {
	all := slices.Contains(args, "--all")
	id := ""
	for _, arg := range args {
		if arg != "--all" {
			id = arg
		}
	}
	removed, running, failure := lforward.Remove(*store, contextName, device, id, all, 5*time.Second)
	if failure != nil {
		return writeCommandError(app.stdout, app.stderr, "forward", jsonMode, render.ClientUsage, failure.Message, failure.Next, failure.Code)
	}
	if removed == nil {
		removed = []string{}
	}
	if running == nil {
		running = []string{}
	}
	human := fmt.Sprintf("Ended: %s\n", strings.Join(removed, ", "))
	if len(running) > 0 {
		human += fmt.Sprintf("Still stopping: %s (frostline forward status)\n", strings.Join(running, ", "))
	}
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "forward", "removed": removed, "still_running": running}, human)
}

// launchForwardDaemon starts this front as the detached daemon of one forward, in its own session so the terminal's Ctrl-C and
// hang-up do not reach it; `forward rm` ends it. Its output goes to the forward's log file.
func launchForwardDaemon(executable, payload, confDir string) lforward.Launch {
	return func(log *os.File) (*lforward.Child, error) {
		cmd := exec.Command(executable, forwardDaemonCommand, payload) //nolint:noctx,gosec // G204: this front, with the JSON of one forward; detached, it outlives this command and `forward rm` ends it
		cmd.Env = append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
		cmd.Stdout, cmd.Stderr = log, log
		cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := cmd.Start(); err != nil {
			return nil, fmt.Errorf("start the forward daemon: %w", err)
		}
		gone := make(chan struct{})
		go func() { _ = cmd.Wait(); close(gone) }()
		return &lforward.Child{Exited: gone, Stop: func() { _ = cmd.Process.Signal(syscall.SIGTERM) }}, nil
	}
}

// forwardDaemon is the detached daemon: the laptop end of one forward, until the box ends it, `forward rm` stops it (SIGTERM),
// or the token is no longer accepted.
func (app *frontend) forwardDaemon(ctx context.Context, payload string) int {
	var in forwardDaemonSpec
	if err := json.Unmarshal([]byte(payload), &in); err != nil || in.Context == "" || in.Config == "" {
		_, _ = fmt.Fprintln(app.stderr, "frostline: the forward daemon was not given a forward")
		return 2
	}
	if !lforward.NameRE.MatchString(in.Context) || (in.Device != "" && !lforward.NameRE.MatchString(in.Device)) {
		_, _ = fmt.Fprintln(app.stderr, "frostline: the forward daemon was given a bad context or device name")
		return 2
	}
	if _, err := lforward.ParseTarget(in.Spec.To); err != nil || in.Spec.Port < 1 || in.Spec.Port > 65535 || in.Spec.ID != strconv.Itoa(in.Spec.Port) {
		_, _ = fmt.Fprintln(app.stderr, "frostline: the forward daemon was given a bad forward")
		return 2
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	daemon := lforward.NewDaemon(&lforward.Config{
		Dial: boxEndDialer(executable, in.Config, in.Context, in.Device), Store: lforward.Store{Root: in.Config},
		Context: in.Context, Device: in.Device, Spec: in.Spec, Timing: lforward.DefaultTiming(),
	})
	return daemon.Run(ctx)
}

// boxEndDialer runs `frostline --context C [--device D] forward agent ...` (this front) and carries the frames on its standard
// streams. Its text outside the frames is kept so a refused token can be told from a dropped line.
func boxEndDialer(executable, confDir, contextName, device string) lforward.Dialer {
	return func(_ context.Context, spec lforward.Spec) (*lforward.Channel, error) {
		argv := []string{"--context", contextName}
		if device != "" {
			argv = append(argv, "--device", device)
		}
		argv = append(argv, "forward", "agent", "--id", spec.ID, "--port", strconv.Itoa(spec.Port))
		if spec.Name != "" {
			argv = append(argv, "--name", spec.Name)
		}
		if spec.Localhost {
			argv = append(argv, "--localhost")
		}
		toBoxR, toBoxW, err := os.Pipe()
		if err != nil {
			return nil, fmt.Errorf("pipe: %w", err)
		}
		fromBoxR, fromBoxW, err := os.Pipe()
		if err != nil {
			_ = toBoxR.Close()
			_ = toBoxW.Close()
			return nil, fmt.Errorf("pipe: %w", err)
		}
		tail := &textTail{}
		cmd := exec.Command(executable, argv...) //nolint:noctx,gosec // G204: this front, with the words of one forward; the session ends it (BYE, then Kill after the grace)
		cmd.Env = append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
		cmd.Stdin, cmd.Stdout, cmd.Stderr = toBoxR, fromBoxW, tail
		startErr := cmd.Start()
		_ = toBoxR.Close() // the child holds its ends now
		_ = fromBoxW.Close()
		if startErr != nil {
			_ = toBoxW.Close()
			_ = fromBoxR.Close()
			return nil, fmt.Errorf("start the box end: %w", startErr)
		}
		exited := make(chan struct{})
		go func() { _ = cmd.Wait(); close(exited) }()
		return &lforward.Channel{
			In: toBoxW, Out: fromBoxR,
			Kill: func() {
				_ = cmd.Process.Kill()
				_ = toBoxW.Close()
				_ = fromBoxR.Close()
			},
			Wait: func() { <-exited },
			Exit: func() int {
				select {
				case <-exited:
					return cmd.ProcessState.ExitCode()
				case <-time.After(2 * time.Second):
					return -1
				}
			},
			Stderr: func() string {
				select {
				case <-exited:
				case <-time.After(2 * time.Second):
				}
				return tail.String()
			},
		}, nil
	}
}

// textTail keeps the last few KiB of a child's standard error.
type textTail struct {
	text []byte
	mu   sync.Mutex
}

const textTailMax = 8 << 10

func (t *textTail) Write(p []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.text = append(t.text, p...)
	if len(t.text) > textTailMax {
		t.text = t.text[len(t.text)-textTailMax:]
	}
	return len(p), nil
}

func (t *textTail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.text)
}
