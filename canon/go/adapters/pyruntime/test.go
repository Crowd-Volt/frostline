package pyruntime

import (
	"context"
	"encoding/json"
	"fmt"

	"frostline/ports"
)

// Tester is ports.TestRunner over the Python CLI's `_test-step`: each call one process, as the caller, JSON on its last line.
type Tester struct{ CLI Capturer }

var _ ports.TestRunner = Tester{}

func (s Tester) run(ctx context.Context, t ports.RunAs, phase string, in *ports.TestIn) (map[string]json.RawMessage, error) {
	argv, err := json.Marshal(nonNil(in.Argv))
	if err != nil {
		return nil, fmt.Errorf("the test %s step: %w", phase, err)
	}
	out, runErr := s.CLI.Capture(ctx, stepArgv(t, "_test-step", phase, []string{"--argv", string(argv)}, false), t.Env)
	return decodeStep(out, runErr, "test "+phase)
}

// Check implements ports.TestRunner.
func (s Tester) Check(ctx context.Context, t ports.RunAs, in *ports.TestIn) error {
	_, err := s.run(ctx, t, "check", in)
	return err
}

// List implements ports.TestRunner.
func (s Tester) List(ctx context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	return s.run(ctx, t, "list", in)
}

// Run implements ports.TestRunner.
func (s Tester) Run(ctx context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	return s.run(ctx, t, "run", in)
}

// Spawn implements ports.TestRunner.
func (s Tester) Spawn(ctx context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	return s.run(ctx, t, "spawn", in)
}

// Headless implements ports.TestRunner.
func (s Tester) Headless(ctx context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	return s.run(ctx, t, "headless", in)
}
