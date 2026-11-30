package legacy

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"

	"frostline/ports"
)

// stepRunner is what Recorder runs a step with: the wrapper, one process per call (*Runner).
type stepRunner interface {
	Run(ctx context.Context, req *Request) (Result, error)
}

// Recorder is ports.RecordSteps over the Python CLI's `_record-capture`: each call one process, as the caller, JSON on its last
// line, in the take's private folder. It holds no policy: the verb decides what is asked.
type Recorder struct{ CLI stepRunner }

var _ ports.RecordSteps = Recorder{}

func (r Recorder) run(ctx context.Context, t ports.StopTarget, phase string, in *ports.RecordIn) (ports.StopAnswer, error) {
	words, err := json.Marshal(nonNil(in.Argv))
	if err != nil {
		return nil, fmt.Errorf("the record %s step: %w", phase, err)
	}
	argv := stepArgv(t, "_record-capture", phase, []string{"--argv", string(words)}, false)
	if in.RunOwnerOnly {
		argv = append([]string{"--run-owner-only"}, argv...) // the CLI's own Code Mode custody recheck
	}
	var out, errOut limited
	stderr := io.Writer(&errOut)
	if in.Stderr != nil {
		stderr = io.MultiWriter(&errOut, in.Stderr)
	}
	res, runErr := r.CLI.Run(ctx, &Request{Stdout: &out, Stderr: stderr, Env: t.Env, Argv: argv, Account: t.Account, IODir: in.Work, Commit: in.Commit,
		Output: "json", Step: true})
	if runErr == nil && res.Code != 0 {
		runErr = fmt.Errorf("exit %d: %s", res.Code, strings.TrimSpace(string(errOut.buf)))
	}
	return decodeStep(out.buf, runErr, "record "+phase)
}

// Start implements ports.RecordSteps.
func (r Recorder) Start(ctx context.Context, t ports.StopTarget, in *ports.RecordIn) (ports.StopAnswer, error) {
	return r.run(ctx, t, "start", in)
}

// Run implements ports.RecordSteps.
func (r Recorder) Run(ctx context.Context, t ports.StopTarget, in *ports.RecordIn) (ports.StopAnswer, error) {
	return r.run(ctx, t, "run", in)
}
