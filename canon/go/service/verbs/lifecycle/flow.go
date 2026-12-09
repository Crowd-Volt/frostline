package lifecycleverbs

import (
	"context"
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
}

// A flow acts on the caller's own device (the engine takes its default as the CLI always did) and checks the device itself, as the
// caller, before it acts: it takes the late write gate. Running the same flow again runs its steps again, as it always did; the
// engine and the device's own state decide what a second run finds. It shares its device with the calls that look at it and stop it.
// It is the `flow` action of the `test` verb: Test.Handle hands it the call, under Test's registration (the same flags).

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
	step := &ports.FlowStep{Env: c.Env, Stdout: c.Stdout, Stderr: c.Stderr, Commit: c.Commit, Output: string(c.Output), Device: string(c.Device),
		Args: c.Args.Argv(), RunOwnerOnly: c.RunOwnerOnly, WantOutput: args.Output != nil, WantPicture: args.FailureAs != nil,
		Tree: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) }}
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

// flowCoreLog is where a flow failure's full detail is: the core's own log, in the account's journal.
const flowCoreLog = "journalctl --user -u frostline-core -n 50"

// flowCause is what failed in a flow call, in words that name no private folder: a *ports.PrivateError's What, else fallback. The
// full error, which can name the call's private run folder, goes to the core's own log only.
func flowCause(err error, fallback string) string {
	slog.Warn("flow: the host's part failed", "err", err)
	var named *ports.PrivateError
	if errors.As(err, &named) {
		return named.What
	}
	return fallback
}

// flowNotStarted is the answer of a flow whose engine never started: the box's own refusal in its words, with the administrator's
// step (ports.HostRefusal), else what failed and where its detail is.
func flowNotStarted(err error) service.Reply {
	var host *ports.HostRefusal
	if !errors.As(err, &host) {
		return service.NotStarted(errors.New(flowCause(err, "the host's part failed") + " (the detail is in your core's log: " + flowCoreLog + ")"))
	}
	slog.Warn("flow: the host's part failed", "err", err)
	f := service.Fail(service.ClassInternal, "could not start the command: "+host.Message)
	f.Effect, f.Next = wire.EffectNone, hostNext
	return f.Outcome()
}

// handedOver is the reply of a flow whose output did not all arrive: the engine ran, so what it did is unknown.
func handedOver(message string) service.Reply {
	f := service.Fail(service.ClassInternal, message)
	f.Effect, f.Started = wire.EffectUnknown, true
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
	case args.Devices != nil || args.Config != nil || args.Timings != nil || len(args.Pin) != 0:
		return "--devices, --config, --pin and --timings run a folder of flows, which the frostline command does: frostline test flow DIR --devices N"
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
