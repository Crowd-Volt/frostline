package observeverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

func TestADeviceWithAForwardOrAFrameReaderIsInUse(t *testing.T) {
	t.Parallel()
	forwards := &fakeForwards{found: map[string]ports.ForwardList{"d1": {Live: []json.RawMessage{json.RawMessage(`{}`)}}}}
	leased := map[model.DeviceID]bool{"d2": true}
	v := &Verbs{Forwards: forwards, Clock: RealClock(), Leased: func(_ context.Context, d model.DeviceID) bool { return leased[d] }}
	for device, want := range map[string]string{"d1": "net forward", "d2": "reading the device's frames", "d3": ""} {
		c := &service.Request{}
		c.Device = wire.DeviceID(device)
		got := v.InUse(t.Context(), c)
		if want == "" && got != "" || !strings.Contains(got, want) {
			t.Fatalf("%s: %q", device, got)
		}
	}
}

func TestADeviceWithFrozenFramesOrAMotionCaptureIsInUse(t *testing.T) {
	t.Parallel()
	frozen := newFakeFrame()
	frozen.put("frostline-frame-step-t1.status", `{"state":"frozen"}`)
	capturing := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":1,"frames":3}`}
	idle := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":0}`}
	for name, c := range map[string]struct {
		frame *fakeFrame
		media *fakeMedia
		want  string
	}{"frozen": {frozen, idle, "frozen or being stepped"}, "capture": {newFakeFrame(), capturing, "motion capture"}, "neither": {newFakeFrame(), idle, ""}} {
		v := mediaVerbs(reviewWorld(nil), c.media.opener())
		v.Frame = c.frame.opener()
		r := &service.Request{Commit: func() error { return nil }}
		r.Device = "d1"
		got := v.InUse(t.Context(), r)
		if c.want == "" && got != "" || !strings.Contains(got, c.want) {
			t.Fatalf("%s: %q", name, got)
		}
	}
}
