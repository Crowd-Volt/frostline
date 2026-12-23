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
// forwardDaemonSpec. The daemon speaks to the box through this same front (`--context C _forward-agent ...`), so the box sees an
// ordinary tokened call, and a revoked token stops it.
const forwardDaemonCommand = "_forward-daemon"

const forwardUsage = `frostline net forward [NAME:]PORT [--to localhost:PORT] [--localhost]   the device reaches [NAME:]PORT; each connection goes from this machine to localhost:PORT
                                                 (--localhost: and the running app's own localhost:PORT)
frostline net forward PORT --end                 end the forward of PORT (--all: every forward from this machine)
frostline net status                             the forwards the device carries and the address it reaches them at (runs on the box)
A forward you start is the consent: the box never starts one, and targets stay on this machine's loopback.`

// onBox stands where a context's name does, in a forward's files and its daemon's spec, for a forward started on the box itself. No context
// can have it: a name begins with a letter or a digit.
const onBox = "_box"

type forwardDaemonSpec struct {
	Context string        `json:"context"`
	Device  string        `json:"device"`
	Config  string        `json:"config"`
	Spec    lforward.Spec `json:"spec"`
}

// forwardThroughContext answers `net forward` for a remote context: it runs on this machine, the one that holds the backend, and
// starts or ends a forward here. The box's own `net status` is an ordinary call and never comes here.
func (app *frontend) forwardThroughContext(ctx context.Context, words []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) (int, bool) {
	args := words[2:]
	if slices.Contains(args, "--help") || slices.Contains(args, "-h") || len(args) == 0 {
		_, _ = fmt.Fprintln(app.stdout, forwardUsage)
		if len(args) == 0 {
			return 2, true
		}
		return 0, true
	}
	if !lforward.NameRE.MatchString(rc.Name) {
		return writeCommandError(app.stdout, app.stderr, "net forward", jsonMode, render.ClientUsage, badForwardName, "frostline context ls", 2), true
	}
	return app.forwardFrom(ctx, args, rc.Name, device, jsonMode)
}

const badForwardName = "a context or device name here is letters, digits, '.', '_' and '-' (at most 64)"

// forwardOnBox answers `net forward` typed on the box itself, by the account whose device it is: the backend runs here too, so both ends of
// the forward do.
func (app *frontend) forwardOnBox(ctx context.Context, words []string, device wire.DeviceID, jsonMode bool) int {
	if len(words) == 2 {
		_, _ = fmt.Fprintln(app.stdout, forwardUsage)
		return 2
	}
	cli, _ := app.rnBoxCLI(device, jsonMode)
	if len(cli.Argv) == 0 && app.uid() == 0 {
		return writeCommandError(app.stdout, app.stderr, "net forward", jsonMode, render.ClientPermission,
			"frostline net forward runs as your Unix account, not as root", "run it as your own account", 2)
	}
	if len(cli.Argv) == 0 || !exists(cli.Argv[0]) { // a laptop
		return writeCommandError(app.stdout, app.stderr, "net forward", jsonMode, render.ClientUsage,
			"no box is installed here: from the machine that holds the backend, net forward needs a login to the box", "frostline help team", 2)
	}
	code, _ := app.forwardFrom(ctx, words[2:], onBox, device, jsonMode)
	return code
}

func exists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

// forwardFrom starts or ends a forward from this machine: contextName is a login's name, or onBox.
func (app *frontend) forwardFrom(ctx context.Context, args []string, contextName string, device wire.DeviceID, jsonMode bool) (int, bool) {
	fail := func(kind render.ClientErrorKind, message, next string, code int) (int, bool) {
		return writeCommandError(app.stdout, app.stderr, "net forward", jsonMode, kind, message, next, code), true
	}
	if device != "" && !lforward.NameRE.MatchString(string(device)) {
		return fail(render.ClientUsage, badForwardName, "frostline device list", 2)
	}
	confDir, err := app.configDir()
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	store := lforward.Store{Root: confDir}
	if end := slices.Index(args, "--end"); end >= 0 {
		return app.forwardRemove(ctx, &store, contextName, string(device), slices.Delete(slices.Clone(args), end, end+1), jsonMode), true
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "forward changes require a direct shell as your Unix account", "frostline net status", 2)
	}
	spec, perr := lforward.ParseSpec(args)
	if perr != nil {
		return fail(render.ClientUsage, strings.TrimPrefix(perr.Error(), "lforward: usage: "), "frostline net forward --help", 2)
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	payload, err := json.Marshal(forwardDaemonSpec{Context: contextName, Device: string(device), Config: confDir, Spec: spec})
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	state, failure := lforward.Start(ctx, store, contextName, string(device), spec, launchForwardDaemon(executable, string(payload), confDir, contextName), lforward.StartTimeout)
	if failure != nil {
		kind := render.ClientUsage
		if failure.Kind == "not-allowed" || failure.Kind == "unauthorized" {
			kind = render.ClientPermission
		}
		return fail(kind, failure.Message, failure.Next, failure.Code)
	}
	reach := lforward.Clean(state.Reach)
	if state.LocalhostMapped { // reach is localhost:PORT
		reach = fmt.Sprintf("its own %s, and at %s:%d", reach, lforward.Clean(state.Address), state.Port)
	}
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "net", "forward": state},
		fmt.Sprintf("Forwarding %s on the box to %s here. The device reaches it at %s.\n  End it:  frostline net forward %s --end\n", lforward.Clean(state.ID), lforward.Clean(state.To), reach, lforward.Clean(state.ID))), true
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

func (app *frontend) forwardRemove(ctx context.Context, store *lforward.Store, contextName, device string, args []string, jsonMode bool) int {
	id, all := lforward.RemoveTarget(args)
	removed, running, failure := lforward.Remove(ctx, *store, contextName, device, id, all, 5*time.Second)
	if failure != nil {
		return writeCommandError(app.stdout, app.stderr, "net forward", jsonMode, render.ClientUsage, failure.Message, failure.Next, failure.Code)
	}
	if removed == nil {
		removed = []string{}
	}
	if running == nil {
		running = []string{}
	}
	human := fmt.Sprintf("Ended: %s\n", strings.Join(removed, ", "))
	if len(running) > 0 {
		human += fmt.Sprintf("Still stopping: %s (frostline net status)\n", strings.Join(running, ", "))
	}
	return app.forwardPrint(jsonMode, map[string]any{"ok": true, "cmd": "net", "removed": removed, "still_running": running}, human)
}

// launchForwardDaemon starts this front as the detached daemon of one forward, in its own session so the terminal's Ctrl-C and
// hang-up do not reach it; `net forward --end` ends it. Its output goes to the forward's log file.
func launchForwardDaemon(executable, payload, confDir, contextName string) lforward.Launch {
	return func(log *os.File) (*lforward.Child, error) {
		cmd := exec.Command(executable, forwardDaemonCommand, payload) //nolint:noctx,gosec // G204: this front, with the JSON of one forward; detached, it outlives this command and `net forward --end` ends it
		cmd.Env = forwardEnv(confDir)
		if session := os.Getenv("FROSTLINE_SESSION"); session != "" && contextName == onBox { // the device may be the session's own
			cmd.Env = append(cmd.Env, "FROSTLINE_SESSION="+session)
		}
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

// forwardDaemon is the detached daemon: the laptop end of one forward, until the box ends it, `net forward --end` stops it (SIGTERM),
// or the token is no longer accepted.
func (app *frontend) forwardDaemon(ctx context.Context, payload string) int {
	if restrictedOrigin(app.lookupEnv) { // its launch strips the markers: one here is a restricted caller's own run
		_, _ = fmt.Fprintln(app.stderr, "frostline: forward changes require a direct shell as your Unix account")
		return 2
	}
	var in forwardDaemonSpec
	if err := json.Unmarshal([]byte(payload), &in); err != nil || in.Context == "" || in.Config == "" {
		_, _ = fmt.Fprintln(app.stderr, "frostline: the forward daemon was not given a forward")
		return 2
	}
	if in.Context != onBox && !lforward.NameRE.MatchString(in.Context) || (in.Device != "" && !lforward.NameRE.MatchString(in.Device)) {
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
	dial := boxEndDialer(executable, []string{"--context", in.Context}, forwardEnv(in.Config), in.Device)
	if in.Context == onBox {
		cli, refusal := app.rnBoxCLI(wire.DeviceID(in.Device), false)
		if refusal != "" {
			_, _ = fmt.Fprintln(app.stderr, "frostline: the forward daemon runs as your Unix account, not as root")
			return 2
		}
		dial = boxEndDialer(cli.Argv[0], cli.Argv[1:], cli.Env, in.Device)
	}
	daemon := lforward.NewDaemon(&lforward.Config{
		Dial: dial, Store: lforward.Store{Root: in.Config},
		Context: in.Context, Device: in.Device, Spec: in.Spec, Timing: lforward.DefaultTiming(),
	})
	return daemon.Run(ctx)
}

// forwardEnv is the environment of a front that this one starts for a forward through a context: no marker of ours but the config folder.
func forwardEnv(confDir string) []string {
	return append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
}

// boxEndDialer runs `frostline --context C [--device D] _forward-agent ...` (this front), or the box's own front without a context, and
// carries the frames on its standard streams. Its text outside the frames is kept so a refused token can be told from a dropped line.
func boxEndDialer(executable string, words, environ []string, device string) lforward.Dialer {
	return func(_ context.Context, spec lforward.Spec) (*lforward.Channel, error) {
		argv := slices.Clone(words)
		if device != "" {
			argv = append(argv, "--device", device)
		}
		argv = append(argv, "_forward-agent", "--id", spec.ID, "--port", strconv.Itoa(spec.Port))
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
		cmd.Env = environ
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

// writeNetStatus answers `net status` through a context: the box's own reply (the forwards it sees and the address), with the
// forwards this machine's daemons carry added as "carried" (their health, daemon and start time), so one call tells both ends.
func (app *frontend) writeNetStatus(box []byte, code int, jsonMode bool, rc *remote.Resolved, device wire.DeviceID) int {
	var rows []lforward.Row
	if code == 0 && rc != nil && lforward.NameRE.MatchString(rc.Name) && (device == "" || lforward.NameRE.MatchString(string(device))) {
		if confDir, err := app.configDir(); err == nil {
			rows = (lforward.Store{Root: confDir}).Rows(rc.Name, string(device))
		}
	}
	out := box
	if code == 0 {
		out = lforward.WithCarried(box, rows, jsonMode)
	}
	_, _ = app.stdout.Write(out)
	return code
}
