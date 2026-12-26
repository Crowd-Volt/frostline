package lifecycleverbs

import (
	"context"
	"errors"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// orientations are the device orientations `device rotate` takes by name (frostline_core.DEVICE_ORIENTATIONS), besides
// UIDeviceOrientation 1..6.
func orientations() []string {
	return []string{"portrait", "upside-down", "landscape-left", "landscape-right", "face-up", "face-down"}
}

// Settings serves `device appearance` and `device rotate`: the device runtime asks the device's host for the style or the
// orientation and waits for the app to take it (`_runtime device`). They are the core's verbs so that its custody check
// (service/custody.go) judges an agent's call before anything acts: an agent session sets only its own devices.
type Settings struct {
	Device ports.DeviceSettings
	Reads
}

// Natives are the two verbs, ready to register. Setting the same style or orientation again leaves the device as it is.
func (h *Settings) Natives() []service.Native {
	return []service.Native{
		{Name: "device appearance", Handle: h.appearance, Usage: appearanceUsage, Repeat: service.Converges},
		{Name: "device rotate", Handle: h.rotate, Usage: rotateUsage, Repeat: service.Converges},
	}
}

func appearanceUsage(a service.Args) *service.Failure {
	args, ok := typedArgs[schema.DeviceAppearanceArgs](a)
	if ok && args.Style != nil && slices.Contains([]string{"light", "dark"}, strings.ToLower(*args.Style)) {
		return nil
	}
	return cliFail("usage", "appearance is light or dark", map[string]any{"next": nextstep.Help("device appearance")})
}

func rotateUsage(a service.Args) *service.Failure {
	args, ok := typedArgs[schema.DeviceRotateArgs](a)
	if ok && args.Orientation != nil {
		name := strings.ToLower(*args.Orientation)
		if n, err := strconv.Atoi(name); slices.Contains(orientations(), name) || err == nil && n >= 1 && n <= 6 {
			return nil
		}
	}
	return cliFail("usage", "orientation must be one of "+strings.Join(orientations(), ", ")+" or 1..6", map[string]any{"next": nextstep.Help("device rotate")})
}

func (h *Settings) appearance(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, _ := typedArgs[schema.DeviceAppearanceArgs](c.Args) // Usage admitted it
	wait := ""
	if args.Wait != nil && args.Wait.Number != nil {
		wait = strconv.FormatFloat(*args.Wait.Number, 'g', -1, 64)
	} else if args.Wait != nil && args.Wait.Text != nil {
		wait = *args.Wait.Text
	}
	return h.answer(c, "device appearance", started, func(as ports.RunAs) (ports.Report, error) {
		return h.Device.Appearance(ctx, as, strings.ToLower(*args.Style), wait)
	}, "appearance", "applied_scenes", "screen_changed")
}

func (h *Settings) rotate(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, _ := typedArgs[schema.DeviceRotateArgs](c.Args) // Usage admitted it
	return h.answer(c, "device rotate", started, func(as ports.RunAs) (ports.Report, error) {
		return h.Device.Rotate(ctx, as, strings.ToLower(*args.Orientation))
	}, "device", "interface", "followed")
}

// answer asks the runtime, as the caller on the call's device, and answers with what it reports; its human line names the shown
// fields.
func (h *Settings) answer(c *service.Request, cmd string, started time.Time, ask func(ports.RunAs) (ports.Report, error), shown ...string) (service.Reply, error) {
	if h.Device == nil {
		return h.stepFailure(c, cmd, started, errors.New("no device runtime"))
	}
	obj, err := ask(h.asker(c))
	if err != nil {
		return h.stepFailure(c, cmd, started, err)
	}
	res, err := stepAnswerOf(obj)
	if err != nil {
		return h.stepFailure(c, cmd, started, err)
	}
	return h.reply(c, cmd, started, res, func(m status.Marks) []string {
		parts := make([]string, 0, len(shown))
		for _, k := range shown {
			if v, ok := res[k]; ok {
				parts = append(parts, k+" "+pyStr(v))
			}
		}
		return []string{m.OK + " " + cmd + " · " + strings.Join(parts, ", ")}
	})
}
