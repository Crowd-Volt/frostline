package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/service"
)

// Apps serves `frostline apps` (frostline_commands/host_reads.apps): the registry's apps with the name `up` takes for each.
type Apps struct{ Reads }

var nonAlnum = regexp.MustCompile(`[^0-9a-z]+`)

// norm is frostline_human.norm.
func norm(s string) string { return nonAlnum.ReplaceAllString(strings.ToLower(s), "") }

// Handle answers one apps call.
func (h *Apps) Handle(_ context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	w := h.who(c)
	apps, err := h.Apps(w.Account)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	}
	apps = withUpNames(apps, w.Account, w.Team)
	if apps == nil {
		apps = []lifecycle.App{}
	}
	res := map[string]any{"ok": true, "apps": apps, "dir": h.AppsDir}
	return h.reply(c, "apps", started, res, func(m status.Marks) []string { return appsLines(apps) })
}

// withUpNames is frostline._apps_with_up_names (DOGFOOD-2 #17): one name per app, the one `up` takes.
func withUpNames(apps []lifecycle.App, caller string, team bool) []lifecycle.App {
	set := func(a *lifecycle.App, v string) { a.Up = &v }
	if !team || caller == "" {
		for i := range apps {
			set(&apps[i], apps[i].Name)
		}
		return apps
	}
	mine := map[string]bool{}
	for i := range apps {
		if short, ok := mineShort(&apps[i], caller); ok {
			mine[norm(short)] = true
		}
	}
	for i := range apps {
		a := &apps[i]
		if short, ok := mineShort(a, caller); ok {
			set(a, short)
		} else if a.Shared && mine[norm(a.Name)] {
			a.Up = nil
			a.Note = fmt.Sprintf("hidden by your own app %s/%s: up %s starts yours. To start this shared one, remove yours (frostline remove %s) or add yours again under another --name",
				caller, a.Name, a.Name, a.Name)
		} else {
			set(a, a.Name)
		}
	}
	return apps
}

func mineShort(a *lifecycle.App, caller string) (string, bool) {
	if a.Owner == nil || *a.Owner != caller {
		return "", false
	}
	_, short, ok := strings.Cut(a.Name, "/")
	return short, ok
}

// appsLines is frostline_human.r_apps (no colour).
func appsLines(apps []lifecycle.App) []string {
	if len(apps) == 0 {
		return []string{"No apps added yet.  Add one: frostline add MyApp.app   (or try: frostline up settings)"}
	}
	width := 0
	for i := range apps {
		width = max(width, len([]rune(apps[i].Name)))
	}
	var lines []string
	for i := range apps {
		a := &apps[i]
		line := fmt.Sprintf("%-*s  %-10s %s", width, a.Name, deref(a.Version), deref(a.BundleID))
		if recipe := recipeLine(a.Launch); recipe != "" {
			line += "  up replays: " + recipe
		}
		lines = append(lines, line)
	}
	return append(lines, "Launch one: frostline up NAME")
}

// recipeLine is frostline_human.recipe_line over an app's launch settings.
func recipeLine(launch json.RawMessage) string {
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
			if v != "" {
				parts = append(parts, "--"+k+" "+v)
			}
		default:
			parts = append(parts, fmt.Sprintf("--%s %v", k, v))
		}
	}
	return strings.Join(parts, " ")
}
