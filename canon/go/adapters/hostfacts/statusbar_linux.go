package hostfacts

import (
	"context"
	"encoding/json"
	"path/filepath"
	"regexp"

	"frostline/domain/model"
)

var deviceProfileID = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,63}$`)

// StatusBarHeight reads how tall the status bar of the device is, in points, from the device profile the session runs (the kit's
// devices/ID.json, chrome.status_bar_height). It is 0 when the session, the profile or the number is not there: no band is then
// assumed.
func StatusBarHeight(home, state string, uid uint32, book StateBook) func(context.Context, model.DeviceID) float64 {
	return func(ctx context.Context, device model.DeviceID) float64 {
		session, err := ReadControlSession(ctx, state, uid, device, book)
		if err != nil || !deviceProfileID.MatchString(session.DeviceType) {
			return 0
		}
		for _, dir := range []string{filepath.Join(home, "stack", "devices"), filepath.Join(home, "devices")} {
			raw, ok := readInstalled(filepath.Join(dir, session.DeviceType+".json"))
			if !ok {
				continue
			}
			var profile struct {
				Chrome struct {
					Height float64 `json:"status_bar_height"`
				} `json:"chrome"`
			}
			if json.Unmarshal(raw, &profile) == nil && profile.Chrome.Height > 0 {
				return profile.Chrome.Height
			}
		}
		return 0
	}
}
