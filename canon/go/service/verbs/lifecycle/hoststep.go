package lifecycleverbs

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// asker is who the runtime's read-only questions are asked as: the caller, on the device the call names.
func (r *Reads) asker(c *service.Request) ports.RunAs {
	t := target(c, string(c.Device))
	t.RunOwnerOnly = c.RunOwnerOnly
	return t
}

// stepAnswerOf is a runtime document as the verb's answer: the document's own name and clock are not the verb's.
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
	var step *ports.StopFailure
	if errors.As(err, &step) {
		refused := stepFailureOf(step)
		if strings.HasPrefix(refused.Text("next"), "frostline _runtime") { // the step's own name is nobody's to type
			refused.Step = nextstep.Help(cmd)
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
