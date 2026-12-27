package lifecycleverbs

import "testing"

// A device whose app has ended is up and shows nothing: no list calls it ready.
func TestTheListSaysThatAnAppHasEnded(t *testing.T) {
	relaunch := func(from, pid float64) map[string]any { return map[string]any{"from_pid": from, "pid": pid} }
	exit := map[string]any{"pid": 41.0, "verified": true, "observed_at": "2026-12-25T07:05:48Z"}
	const ended = 1798182348.0 // that time
	// an app that had ended by itself: its relaunch found no process to name
	after := func(pid, t0 float64) map[string]any { return map[string]any{"from_pid": nil, "pid": pid, "t0": t0} }
	for name, c := range map[string]struct {
		doc  map[string]any
		want string
	}{
		"runs":                          {map[string]any{"state": "ready"}, "ready"},
		"drew nothing, still runs":      {map[string]any{"state": "ready", "ui": false}, "ready"},
		"ended before its first screen": {map[string]any{"state": "ready", "ui": false, "app_exited_before_ui": 12.5}, "app-exited"},
		"ended later":                   {map[string]any{"state": "ready", "app_exit": exit}, "app-exited"},
		"relaunched since":              {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{relaunch(41, 57)}}, "ready"},
		"relaunched, then ended":        {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{relaunch(30, 41)}}, "app-exited"},
		"ended, then relaunched":        {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{after(57, ended+5.2)}}, "ready"},
		"the relaunched one ended":      {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{after(41, ended-9.5)}}, "app-exited"},
		"relaunched, ended at once":     {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{after(41, ended+0.6)}}, "app-exited"}, // a record's time is cut to the second
		"a relaunch cut short":          {map[string]any{"state": "ready", "relaunches": []any{map[string]any{"from_pid": 41.0, "pid": 57.0, "t0": ended, "cut_short": true}}}, "ready"},
		"cut short, then a whole one":   {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{map[string]any{"from_pid": 57.0, "pid": 63.0, "t0": ended + 40}}}, "ready"}, // an older kit named nobody for the first
		"a start nobody wrote down":     {map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{after(30, ended-9.5)}}, "app-exited"},
		"loader died, then relaunched":  {map[string]any{"state": "ready", "app_exited_before_ui": 12.5, "relaunches": []any{relaunch(41, 57)}}, "ready"},
		"starting":                      {map[string]any{"state": "launching", "app_exit": exit}, "launching"},
		"over":                          {map[string]any{"state": "ended", "app_exit": exit}, "ended"},
	} {
		h := &Devices{Reads: Reads{}}
		c.doc["id"] = "s-1"
		if got := h.deviceRow(&stored{key: "dev-1", doc: c.doc, alive: c.want != "ended"}, nil)["state"]; got != c.want {
			t.Errorf("%s: %v, want %s", name, got, c.want)
		}
	}
}
