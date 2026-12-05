package observeverbs

import (
	"context"
	"encoding/json"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

// InUse says why the call's device is in the middle of something that ends with its launch, "" when nothing is: a `net
// forward` (it belongs to the session), frozen or stepped frames, a motion capture, or a reader of its frames (a recording, a
// UI test). `relaunch` asks before it starts a device again.
func (v *Verbs) InUse(ctx context.Context, c *service.Request) string {
	device := model.DeviceID(c.Device)
	if v.Forwards != nil && len(v.Forwards.List(ctx, string(c.Device)).Live) > 0 {
		return "a `net forward` is live, which ends with the launch (after `down` and `up`, run it again)"
	}
	if v.Frame != nil {
		if clock, err := v.Frame(ctx, device, ports.Waiter{Now: v.Clock.Now, Wait: v.Clock.Wait}); err == nil && clock != nil {
			_, held := clock.Hold()
			clock.Close()
			if held {
				return "the device's frames are frozen or being stepped"
			}
		}
	}
	var capture struct {
		On json.Number `json:"on"`
	}
	if state := v.captureOf(ctx, c); json.Unmarshal(state, &capture) == nil && capture.On != "" && capture.On != "0" {
		return "a motion capture is running"
	}
	if v.Leased != nil && v.Leased(ctx, device) {
		return "something is reading the device's frames (a recording or a UI test)"
	}
	return ""
}

// captureOf is CaptureState on a core that reaches a device's motion capture.
func (v *Verbs) captureOf(ctx context.Context, c *service.Request) json.RawMessage {
	if v.Media == nil {
		return nil
	}
	return v.CaptureState(ctx, c)
}
