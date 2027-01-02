package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/flowplan"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const (
	// flowMaxTar is the most one flow's folder may be as a tar: the files within 64 MiB and their headers.
	flowMaxTar = 80 << 20
	// flowWallTime is the most one flow may run: the engine stops after that, whatever its own --deadline says.
	flowWallTime = time.Hour
)

// Flow serves `frostline test flow` (frostline_core.cmd_flow): a Maestro flow, run on the caller's device by the Python flow engine,
// which is a hidden step behind this verb. Go answers the call: it reads the arguments, holds the caller's files (the flow and the
// folder it brings along) and environment values in a private run folder the engine reads, and hands back the folder the caller
// asked for and the failure picture. The engine's own answer (its report, the step that failed) goes out as it prints it, and its
// exit status is the call's: 0 passed, 11 a step failed, 2 usage.
type Flow struct {
	Runs   ports.FlowRuns
	Budget Budget
	// Kept keeps each run's flow for `up --state RUN:STATE` (nil: no run is kept).
	Kept ports.FlowRunStore
	// Record reads a session's record, which names the build a kept run ran on (nil: the run does not know it).
	Record func(ctx context.Context, key string) (doc []byte, found bool, err error)
	// Now is the clock (nil: time.Now).
	Now func() time.Time
	// launches is told the appId of a flow without --app, which may start the app of that id (nil: nobody is).
	launches func(ctx context.Context, bundle string)
}

// A flow acts on the caller's own device (the engine takes its default as the CLI always did) and checks the device itself, as the
// caller, before it acts: it takes the late write gate. Running the same flow again runs its steps again, as it always did; the
// engine and the device's own state decide what a second run finds. It shares its device with the calls that look at it and stop it.
// It is the `flow` action of the `test` verb: Test.Handle hands it the call, under Test's registration (the same flags).

// flowAccount tells the flow's engine whose call it runs: a flow without --app may take one of this account's apps by its appId.
const flowAccount = "FROSTLINE_FLOW_ACCOUNT"

func flowUsage(message string) error { return failure(wire.CodeUsage, message) }

// Handle answers one `test flow` call.
func (h *Flow) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	args, ok := typedArgs[schema.TestFlowArgs](c.Args)
	if !ok || args.File == nil {
		return service.Reply{}, flowUsage("flow takes a flow file")
	}
	if problem := flowProblem(args); problem != "" {
		return service.Reply{}, flowUsage(problem)
	}
	if len(args.Env) > 0 || len(args.EnvFile) > 0 {
		return service.Reply{}, flowUsage("flow environment values must use the typed secret field: a value on a command line or a path to read as the service never reaches the engine")
	}
	if c.InputFile == nil || c.InputKind != wire.FDInDir {
		return service.Reply{}, failure(wire.CodeUsage, "flow needs its folder: run it through the frostline command")
	}
	if c.InputApp != nil {
		return service.Reply{}, flowUsage("flow --app takes the name of an added app: add " + deref0(args.App) + " first (frostline app add PATH), then frostline test flow FILE --app NAME")
	}
	st, err := c.InputFile.Stat()
	if err != nil || st.Size() < 1 || st.Size() > flowMaxTar {
		return service.Reply{}, failure(wire.CodeUsage, "the flow's folder is empty or over 64 MiB")
	}
	hold, err := h.Budget.Reserve(ctx, c.Principal.Account, c.Principal.UID, st.Size(), -1)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "there is no room to hold the flow's folder: try again when your other transfers end")
	}
	defer h.Budget.Release(hold)
	tree, plan, held, refusal := h.folder(c, args, st.Size())
	if refusal != "" {
		return service.Reply{}, flowUsage(refusal)
	}
	if args.App == nil && held != nil && h.launches != nil {
		if text, textErr := held.text(); textErr == nil {
			h.launches(ctx, flowplan.AppID(text))
		}
	}
	var run *flowRun
	if h.Kept != nil && plan != nil && held != nil {
		run = flowRunOf(args, runBy(c), string(c.Device), plan, h.now())
	}
	if c.Private(string(c.Device)) { // a kept run is there for every up --state of the account
		run = nil
	}
	stdout := c.Stdout
	var tail *jsonTail
	if run != nil && c.Output == wire.OutputJSON {
		tail = &jsonTail{dst: c.Stdout}
		stdout = tail
	}
	env := maps.Clone(c.Env)
	if env == nil {
		env = map[string]string{}
	}
	env[flowAccount] = c.Principal.Account
	step := &ports.FlowStep{Env: env, Stdout: stdout, Stderr: c.Stderr, Commit: c.Commit, Output: string(c.Output), Device: string(c.Device),
		Args: withoutUntil(c.Args.Argv()), RunOwnerOnly: c.RunOwnerOnly, WantOutput: args.Output != nil, WantPicture: args.FailureAs != nil,
		Tree: tree}
	if c.TTY.Stdout {
		step.Cols = c.TTY.Cols
	}
	if len(c.FlowEnv) > 0 {
		if step.Stdin, err = flowEnvStdin(c.FlowEnv); err != nil {
			return service.Reply{}, failure(wire.CodeUsage, err.Error())
		}
		step.Args = slices.Insert(step.Args, 1, "--env-file=-") // after `flow`: `test` itself has no options
	}
	runCtx, stop := context.WithTimeout(ctx, flowWallTime)
	defer stop()
	ran, err := h.Runs.Run(runCtx, step)
	if run != nil {
		run.Build = h.ranOn(ctx, run.Device)
	}
	if run != nil && (!ran.Started || held == nil || !keepFlowRun(ctx, h.Kept, run, held.tar)) {
		run = nil
	}
	if tail != nil {
		var named map[string]any
		if run != nil {
			named = run.answer()
		}
		if flushErr := tail.flush(named); flushErr != nil && err == nil {
			err = flushErr
		}
	} else if run != nil && ctx.Err() == nil {
		_, _ = io.WriteString(c.Stdout, flowRunLine(run))
	}
	defer func() {
		for _, file := range []*os.File{ran.Output, ran.Picture} {
			if file != nil {
				_ = file.Close()
			}
		}
	}()
	switch {
	case errors.Is(err, ports.ErrFlowNotCommitted):
		return service.RefusedFailure().Outcome(), nil
	case err != nil && !ran.Started:
		if ctx.Err() != nil {
			return service.Interrupted(), nil // the call ended before the engine started: the pipeline reports it
		}
		return flowNotStarted(err), nil
	case err != nil && ran.Code == 0:
		// The engine said success but its output did not all arrive, or what it left could not be taken: not a success.
		return handedOver("the command's output was cut off: " + flowCause(err, "its output did not all arrive")), nil
	}
	if err != nil { // the flow ended, but what it left for the caller could not be taken: its own exit status stands, and this says why
		_, _ = fmt.Fprintf(c.Stderr, "frostline: the flow's output could not be handed over: %s\n", flowCause(err, "see your core's log"))
	}
	if ctx.Err() == nil && c.Artifact != nil {
		if sendErr := sendFlowArtifacts(c, ran); sendErr != nil {
			return handedOver("the flow ran but its output could not be handed over: " + flowCause(sendErr, "the transfer failed")), nil
		}
	}
	return service.Reply{Code: ran.Code, Started: ran.Started}, nil
}

// folder is how the engine gets the caller's folder: read once into memory when the run is kept or cut (at most flowKeepMax),
// else straight from the caller's descriptor. A refusal is the caller's to fix: --until with no such state, a flow it cannot cut.
func (h *Flow) folder(c *service.Request, args *schema.TestFlowArgs, size int64) (tree func(io.Writer, int64) (int64, error),
	plan *flowplan.Plan, held *flowTree, refusal string) {
	tree = func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) }
	until := deref0(args.Until)
	dry := args.DryRun != nil && *args.DryRun
	switch {
	case until != "" && dry:
		return nil, nil, nil, "--until runs the flow's first steps; --dry-run runs none"
	case until != "" && size > flowKeepMax:
		return nil, nil, nil, fmt.Sprintf("--until takes a flow sent with a folder of at most %d MiB", flowKeepMax>>20)
	case dry || size > flowKeepMax || (until == "" && h.Kept == nil):
		return tree, nil, nil, ""
	}
	held, err := readFlowTree(tree, deref0(args.File), deref0(args.FlowRoot))
	if err != nil {
		return nil, nil, nil, "the flow's folder could not be read: " + err.Error()
	}
	text, err := held.text()
	if err == nil {
		plan, err = flowplan.Read(text)
	}
	tree = copier(held.tar)
	if err == nil && plan == nil {
		err = flowplan.ErrShape
	}
	if until == "" {
		if err != nil { // a flow this reader does not read runs all the same; its run is not kept
			return tree, nil, held, ""
		}
		return tree, plan, held, ""
	}
	if err != nil || plan == nil {
		return nil, nil, nil, "--until: " + fmt.Sprint(err)
	}
	state, why := untilStep(plan, until)
	if why != "" {
		return nil, nil, nil, why
	}
	cut, _, err := held.cut(plan, state.Step, false)
	if err != nil {
		return nil, nil, nil, "--until: " + err.Error()
	}
	return copier(cut), plan, held, ""
}

// ranOn is the build that device runs, by its record.
func (h *Flow) ranOn(ctx context.Context, device string) ownBuild {
	var rec struct {
		App ownBuild `json:"app"`
	}
	if h.Record != nil {
		if raw, found, err := h.Record(ctx, cmp.Or(device, soloKey)); err != nil || !found || json.Unmarshal(raw, &rec) != nil {
			return ownBuild{}
		}
	}
	return rec.App
}

func (h *Flow) now() time.Time {
	if h.Now != nil {
		return h.Now()
	}
	return time.Now()
}

// runBy is the agent session a call acts for, "" for a call made outside one.
func runBy(c *service.Request) string {
	if c.RunOwnerOnly {
		return c.Session
	}
	return ""
}

// flowCause is what failed in a flow call, in words that name no private folder (service.Cause).
func flowCause(err error, fallback string) string { return service.Cause("flow", err, fallback) }

// flowNotStarted is the answer of a flow whose engine never started: the box's own refusal in its words, with the administrator's
// step (ports.HostRefusal), else what failed (a flow error the adapter did not name says only that the host's part failed).
func flowNotStarted(err error) service.Reply {
	var host *ports.HostRefusal
	if !errors.As(err, &host) {
		if named := (*ports.PrivateError)(nil); !errors.As(err, &named) {
			err = &ports.PrivateError{What: "the host's part failed", Err: err}
		}
		return service.NotStarted(err)
	}
	slog.Warn("flow: the host's part failed", "err", err)
	f := service.Fail(service.ClassInternal, "could not start the command: "+host.Message)
	f.Effect, f.Step = wire.EffectNone, nextstep.Words(hostHint)
	return f.Outcome()
}

// handedOver is the reply of a flow whose output did not all arrive: the engine ran, so what it did is unknown.
func handedOver(message string) service.Reply {
	f := service.Fail(service.ClassInternal, message)
	f.Effect, f.Started, f.Step = wire.EffectUnknown, true, nextstep.Words(service.InCoreLog)
	return f.Outcome()
}

// flowProblem is what is wrong with a flow call's arguments, in the words the caller reads, or "".
func flowProblem(args *schema.TestFlowArgs) string {
	file, root := deref0(args.File), deref0(args.FlowRoot)
	switch ext := strings.ToLower(path.Ext(file)); {
	case ext != ".yaml" && ext != ".yml":
		return "flow takes a .yaml or .yml file (a .json flow runs on your machine)"
	case !flowPath(file) || !flowPath(root) || path.Dir(file) == file:
		return "the flow's path must be absolute"
	case file != root && !strings.HasPrefix(file, strings.TrimSuffix(root, "/")+"/"):
		return "the flow is not inside the folder it was sent with"
	case deref0(args.Secrets) != "":
		return "--secrets is for .json flows, which run on your machine; a YAML flow takes --env-file"
	case args.Devices != nil || args.Config != nil || args.Timings != nil || len(args.Pin) != 0 || len(args.IncludeTags) != 0 || len(args.ExcludeTags) != 0 || (args.AdoptUp != nil && *args.AdoptUp) ||
		args.DeviceType != nil || args.Runtime != nil:
		return "--devices, --config, --include-tags, --exclude-tags, --pin, --timings, --adopt-up, --device-type and --runtime run a folder of flows, which the frostline command does: frostline test flow DIR --devices N"
	}
	return ""
}

// flowPath is an absolute, clean path with no NUL.
func flowPath(p string) bool {
	return filepath.IsAbs(p) && path.Clean(p) == p && !strings.ContainsRune(p, 0) && !slices.Contains(strings.Split(p, "/"), "..")
}

// sendFlowArtifacts hands the caller the folder they named and, when no folder was named, the picture of the screen at the step that
// failed. The destination names are the arguments' own, so the front writes each as the caller.
func sendFlowArtifacts(c *service.Request, ran ports.FlowRan) error {
	if ran.Output != nil {
		if err := c.Artifact(wire.Artifact{Name: "output", Kind: wire.ArtifactDir, Size: ran.OutputSize}, ran.Output); err != nil {
			return err
		}
	}
	if ran.Picture != nil {
		return c.Artifact(wire.Artifact{Name: "failure_as", Kind: wire.ArtifactFile, Size: ran.PictureSize, Mode: 0}, ran.Picture)
	}
	return nil
}

// flowEnvStdin formats wire-validated values for the engine's env-file parser. That parser removes a matching pair of quotes
// without interpreting escapes.
func flowEnvStdin(values map[string]string) (*strings.Reader, error) {
	if err := wire.ValidateFlowEnv(values); err != nil {
		return nil, fmt.Errorf("flow environment: %w", err)
	}
	var body strings.Builder
	for _, name := range slices.Sorted(maps.Keys(values)) {
		body.WriteString(name)
		body.WriteString("=\"")
		body.WriteString(values[name])
		body.WriteString("\"\n")
	}
	return strings.NewReader(body.String()), nil
}
