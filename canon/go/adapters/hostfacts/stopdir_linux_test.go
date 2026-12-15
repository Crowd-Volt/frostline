package hostfacts

import (
	"testing"

	"frostline/internal/statelayout"
)

// A record that moved to another device after a prepared-device swap names the folder its supervisor watches; the stop
// file goes there only when that folder is another device's own folder under the same state, never anywhere else.
func TestTheStopFileGoesToTheSupervisorsDeviceFolderOnly(t *testing.T) {
	state := "/state"
	own := statelayout.DeviceRoot(state, "dev")
	other := statelayout.DeviceRoot(state, "dev-p1")
	for _, c := range []struct {
		doc  map[string]any
		want string
	}{
		{map[string]any{}, own},
		{map[string]any{"stop_dir": own}, own},
		{map[string]any{"stop_dir": other}, other},
		{map[string]any{"stop_dir": 7}, own},
		{map[string]any{"stop_dir": "/tmp"}, own},
		{map[string]any{"stop_dir": other + "/.."}, own},
		{map[string]any{"stop_dir": statelayout.DeviceRoot("/elsewhere", "dev-p1")}, own},
		{map[string]any{"stop_dir": statelayout.DeviceRoot(state, "../x")}, own},
		{map[string]any{"stop_dir": statelayout.DeviceRoot(state, "Bad Name")}, own},
	} {
		if got := stopDir(state, "dev", c.doc); got != c.want {
			t.Errorf("stopDir(%v) = %q, want %q", c.doc["stop_dir"], got, c.want)
		}
	}
}
