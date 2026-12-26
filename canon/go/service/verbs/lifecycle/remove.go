package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"path"
	"path/filepath"
	"strings"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Remove serves `frostline app remove` (frostline_commands.lifecycle.remove): an added app, its copy in the registry and the
// records beside it. It has no device of its own. The registry takes the app out by one rename under the install lock, so an
// add of the same name, made at any moment, files a whole new app or finds none: never half of the old one.
type Remove struct {
	Store ports.AppRemover
	Reads
}

// Handle answers one remove call.
func (h *Remove) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.AppRemoveArgs](c.Args)
	if !ok || args.Target == nil {
		return service.Reply{}, failure(wire.CodeUsage, "app remove takes the added app to remove")
	}
	target := *args.Target
	var (
		picked     lifecycle.App
		listed     []lifecycle.App
		rel        string
		pickErr    error
		sessionErr error
	)
	plan := &ports.AppRemoval{
		Pick: func() (string, bool) {
			listed, pickErr = h.Apps()
			if pickErr != nil {
				return "", false
			}
			var found bool
			rel, found = h.pick(listed, target, &picked)
			return rel, found
		},
		Busy: func(isApp func(string) bool) *ports.AppError {
			busy, err := h.running(ctx, c.Reaches, isApp, path.Base(rel))
			sessionErr = err
			if err != nil {
				return &ports.AppError{Class: "device-failed", What: "the session records could not be read"}
			}
			return busy
		},
	}
	removed, err := h.Store.Remove(plan)
	var refusal *ports.AppError
	switch {
	case pickErr != nil || sessionErr != nil:
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	case errors.Is(err, ports.ErrNoApp):
		names := make([]string, 0, len(listed))
		for i := range listed {
			names = append(names, listed[i].Name)
		}
		return h.refuseApp(c, "app remove", started, refusedApp("not-found", "no added app called "+observe.PyRepr(target),
			nextstep.Frostline("app", "list")), map[string]any{"apps": names})
	case errors.As(err, &refusal):
		return h.refuseApp(c, "app remove", started, refusal, nil)
	case err != nil:
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app could not be removed")
	}
	name := picked.Name
	if name == "" {
		name = strings.TrimSuffix(filepath.Base(removed.Path), ".app")
	}
	saved := name
	if id := deref0(picked.BundleID); id != "" { // once the app is gone its name picks nothing: only the bundle id finds its data
		saved = id
	}
	res := map[string]any{"ok": true, "removed": name, "path": removed.Path,
		"note": fmt.Sprintf("its saved data stays on each device (frostline state clear %s)", observe.ShellQuote(saved))}
	return h.reply(c, "app remove", started, res, func(m status.Marks) []string {
		return []string{fmt.Sprintf("%s remove · removed %s, path %s, note %s", m.OK, name, removed.Path, res["note"])}
	})
}

// pick is the registry entry target means: an absolute path of a folder of the registry, else a name as `up` takes it, except that
// a name that only some app's name holds is no app's (stock took it: a repeated `remove foo`, foo being gone, removed foobar). picked
// is the listed app the entry is, when it is listed.
func (h *Remove) pick(listed []lifecycle.App, target string, picked *lifecycle.App) (string, bool) {
	if rel, found := h.Store.Locate(target); found {
		for i := range listed {
			if listed[i].Path == path.Join(h.AppsDir, rel+".app") {
				*picked = listed[i]
			}
		}
		return rel, true
	}
	hit, found := lifecycle.ResolveApp(listed, target, "", false)
	if !found {
		return "", false
	}
	*picked = hit
	return strings.TrimSuffix(strings.TrimPrefix(hit.Path, h.AppsDir+"/"), ".app"), true
}

// running refuses while a live session runs the app: a session record that is not ended or failed, whose supervisor is alive
// and whose app source is the app being removed. A device the call does not reach (a private one) is not named.
func (h *Remove) running(ctx context.Context, reaches func(device string) bool, isApp func(string) bool, stem string) (busy *ports.AppError, err error) {
	sessions, err := h.load(ctx)
	if err != nil {
		return nil, err
	}
	for _, s := range sessions {
		if terminal(str(s.doc, "state")) || !s.alive {
			continue
		}
		source := "/nonexistent"
		if rec, isMap := s.doc["app"].(map[string]any); isMap {
			if v := str(rec, "source"); v != "" {
				source = v
			}
		}
		if !isApp(source) {
			continue
		}
		where, look := "the solo session", nextstep.Frostline("status")
		if device := str(s.doc, "device"); device != "" {
			where, look = device, nextstep.Frostline("--device", device, "status")
		}
		if !reaches(str(s.doc, "device")) {
			where, look = aPrivateDevice, nextstep.Frostline("device", "list", "--private")
		}
		// somebody may be at work on it: the step looks, and stopping it is the reader's own choice
		return &ports.AppError{Class: "busy", What: fmt.Sprintf("%s is running on %s; stop it first, once nobody works on it", stem, where),
			Step: look}, nil
	}
	return
}
