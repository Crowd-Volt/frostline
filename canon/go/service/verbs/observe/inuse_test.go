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
