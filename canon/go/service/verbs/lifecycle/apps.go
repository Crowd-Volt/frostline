package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/service"
)

// Apps serves `frostline app list` (frostline_commands/host_reads.apps): the registry's apps with the name `up` takes for each.
type Apps struct{ Reads }

// Handle answers one apps call.
func (h *Apps) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	apps, err := h.Apps()
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	}
	apps = h.withWebGL(withUpNames(apps))
	h.markUnused(ctx, apps, c.Output != wire.OutputJSON)
	if apps == nil {
		apps = []lifecycle.App{}
	}
	res := map[string]any{"ok": true, "apps": apps, "dir": h.AppsDir}
	return h.reply(c, "app list", started, res, func(m status.Marks) []string { return appsLines(apps) })
}

// withUpNames is frostline._apps_with_up_names (DOGFOOD-2 #17): one name per app, the one `up` takes.
func withUpNames(apps []lifecycle.App) []lifecycle.App {
	for i := range apps {
		name := apps[i].Name
		apps[i].Up = &name
	}
	return apps
}

// withWebGL gives each app its saved WebGL setting.
func (h *Apps) withWebGL(apps []lifecycle.App) []lifecycle.App {
	for i := range apps {
		if h.WebGL == nil || apps[i].BundleID == nil {
			continue
		}
		if setting, found := h.WebGL.WebGLSetting(*apps[i].BundleID); found {
			apps[i].WebGL = &setting
		}
	}
	return apps
}

// appsLines is frostline_human.r_apps (no colour).
func appsLines(apps []lifecycle.App) []string {
	if len(apps) == 0 {
		return []string{"No apps added yet.  Add one: frostline app add MyApp.app   (or try: frostline up settings)"}
	}
	width := 0
	for i := range apps {
		width = max(width, len([]rune(apps[i].Name)))
	}
	var lines []string
	for i := range apps {
		a := &apps[i]
		line := fmt.Sprintf("%-*s  %-10s %s", width, a.Name, deref(a.Version), deref(a.BundleID))
		if recipe := recipeLine(a.Launch, a.WebGL != nil); recipe != "" {
			line += "  up replays: " + recipe
		}
		if a.WebGL != nil {
			line += "  " + a.WebGL.Brief()
		}
		lines = append(lines, line)
		if a.Unused != nil {
			lines = append(lines, unusedLine(a))
		}
	}
	return append(lines, "Launch one: frostline up NAME")
}

// recipeLine is frostline_human.recipe_line over an app's launch settings. An app with a saved WebGL setting takes it over
// whatever its recipe's variant says, so those words are left out (saved).
func recipeLine(launch json.RawMessage, saved bool) string {
	var doc struct {
		Recipe map[string]any `json:"recipe"`
	}
	dec := json.NewDecoder(bytes.NewReader(launch))
	dec.UseNumber()
	if len(launch) == 0 || dec.Decode(&doc) != nil {
		return ""
	}
	var parts []string
	for _, k := range []string{"variant", "minutes", "timezone"} {
		switch v := doc.Recipe[k].(type) {
		case nil:
		case string:
			if k == "variant" && saved {
				v = lifecycle.WithoutWebGL(v)
			}
			if v != "" {
				parts = append(parts, "--"+k+" "+v)
			}
		default:
			parts = append(parts, fmt.Sprintf("--%s %v", k, v))
		}
	}
	return strings.Join(parts, " ")
}
