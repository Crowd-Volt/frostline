package legacy

import (
	"context"
	"encoding/json"

	"frostline/ports"
)

// HostSteps is ports.HostSteps over the Python CLI's `_host-step`: each call one process, as the caller, JSON on its last line.
// It holds no policy: the verb decides what is asked and what the answer means.
type HostSteps struct{ CLI Capturer }

var _ ports.HostSteps = HostSteps{}

// Step implements ports.HostSteps. A step that fails (it exits non-zero with its refusal as JSON) is a *ports.StopFailure.
func (h HostSteps) Step(ctx context.Context, t ports.StopTarget, phase string, flags ...string) (map[string]json.RawMessage, error) {
	out, err := h.CLI.Capture(ctx, stepArgv(t, "_host-step", phase, flags, false), t.Env, t.Account)
	return decodeStep(out, err, phase)
}
