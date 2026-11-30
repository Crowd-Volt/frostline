package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// step asks the device runtime one question as the caller (`_host-step`). A refusal of the step (the CLI's own: no session, a
// device that is private) is a *ports.StopFailure; any other error is the step itself failing.
func (r *Reads) step(ctx context.Context, c *service.Request, phase string, flags ...string) (map[string]json.RawMessage, error) {
	if r.Steps == nil {
		return nil, errors.New("no host steps")
	}
	t := target(c, string(c.Device))
	t.RunOwnerOnly = c.RunOwnerOnly
	return r.Steps.Step(ctx, t, phase, flags...)
}

// stepAnswerOf is a step's object as the verb's answer: the step's own name and clock are not the verb's.
func stepAnswerOf(obj map[string]json.RawMessage) (map[string]any, error) {
	out := make(map[string]any, len(obj))
	for k, v := range obj {
		if k == "cmd" || k == "ms" {
			continue
		}
		var x any
		if err := json.Unmarshal(v, &x); err != nil {
			return nil, fmt.Errorf("the step's %s: %w", k, err)
		}
		out[k] = x
	}
	return out, nil
}

// stepFailure answers a step that failed: its own refusal as the CLI made it, else the verb's device failure.
func (r *Reads) stepFailure(c *service.Request, cmd string, started time.Time, err error) (service.Reply, error) {
	var refused *ports.StopFailure
	if errors.As(err, &refused) {
		if next := rawText(refused.Fields, "next"); strings.HasPrefix(next, "frostline _host-step") { // the step's own name is nobody's to type
			refused.Fields["next"], _ = json.Marshal("frostline " + cmd + " --help") //nolint:errchkjson // a string
		}
		return r.refuseLaunch(c, cmd, started, refused), nil
	}
	return service.Reply{}, failure(wire.CodeDeviceFailure, "the device runtime's records for "+cmd+" could not be read")
}

// scaled is reply with the wall time and the app time it was, as frostline_core.emit adds them under a time scale.
func (r *Reads) scaled(c *service.Request, cmd string, started time.Time, res map[string]any, timeScale int, human func(status.Marks) []string) (service.Reply, error) {
	if timeScale > 1 {
		ms := round1(float64(r.now().Sub(started).Microseconds()) / 1000)
		res["app_ms"], res["time_scale"] = round1(ms/float64(timeScale)), timeScale
	}
	return r.reply(c, cmd, started, res, human)
}
