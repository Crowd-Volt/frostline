package lifecycleverbs

import (
	"context"
	"encoding/json"

	"frostline/ports"
	"frostline/service"
)

// WarmThrough is the Warmer that asks the runtime for the first launch and the LaunchServices prep of one filed app, as the caller
// who added it. It answers the "warm" and "ls_prep" keys the runtime gave.
func WarmThrough(w ports.AppWarmer) Warmer {
	return func(ctx context.Context, c *service.Request, in WarmApp) (map[string]json.RawMessage, error) {
		as := target(c, string(c.Device))
		as.Env = c.Env
		return w.WarmApp(ctx, as, &ports.WarmSpec{Path: in.Path, Name: in.Name, BundleID: in.BundleID, Warm: in.Warm, OwnLocalhost: in.OwnLocalhost})
	}
}
