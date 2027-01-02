package lifecycle

import (
	"strings"

	"frostline/domain/lazyre"
	"frostline/domain/observe"
)

// The rules of `frostline app remove` that need no host: which registry app a name means. They are
// frostline_human.resolve_registry_app and _resolve_in, which `up`, `relaunch` and `remove` share.

var nonAlnum = lazyre.New(`[^0-9a-z]+`)

// Norm is frostline_human.norm: the name case-folded as str.casefold does (sharp s is ss, the fi ligature fi; REVIEW-1785 B2),
// then everything but ASCII letters and digits left out.
func Norm(s string) string {
	var folded strings.Builder
	for _, r := range s {
		folded.WriteString(observe.FoldRune(r))
	}
	return nonAlnum.ReplaceAllString(folded.String(), "")
}

// SystemBundle is the bundle id of the runtime's own app (Settings, Safari) when name is one of the names `up` starts it by
// (frostline_human.resolve_registry_app): its saved data is kept under that id.
func SystemBundle(name string) (string, bool) {
	switch Norm(name) {
	case "settings", "preferences", "iossettings":
		return "com.apple.Preferences", true
	case "safari":
		return "com.apple.mobilesafari", true
	}
	return "", false
}

// systemApp reports the names of the runtime's own apps: resolve_registry_app answers them from the runtime layer, never from
// the registry, so a registry verb has no added app to find under them.
func systemApp(name string) bool {
	_, ok := SystemBundle(name)
	return ok
}

// ResolveApp is the registry's answer for name as caller sees the registry: the app `frostline up NAME` would start, out of
// apps (frostline_human.list_apps, in its order). A caller of a team box (caller non-empty) means its own apps first (named
// without their OWNER/), then the shared ones, and another member's app only as OWNER/NAME (`remove` takes it to refuse it by its
// owner's name; a launch does not, REVIEW-1799: frostline_human.resolve_registry_app answers a member only theirs and the shared
// ones); a box with no accounts matches
// every app. ok is false when nothing matches, or when more than one does. contains says whether the last resort is allowed,
// the one app whose name merely holds what was asked for: a verb that starts an app may take it, a verb that destroys one must
// not, or a repeat of `remove foo` that found foo gone would take foobar.
func ResolveApp(apps []App, name, caller string, contains bool) (App, bool) {
	if systemApp(name) {
		return App{}, false
	}
	bare := strings.TrimSuffix(name, ".app")
	want := Norm(bare)
	if caller == "" {
		return resolveIn(apps, bare, want, contains)
	}
	if strings.Contains(name, "/") {
		var hit []App
		for i := range apps {
			if apps[i].Name == bare {
				hit = append(hit, apps[i])
			}
		}
		if len(hit) == 1 {
			return hit[0], true
		}
		return App{}, false
	}
	var mine, shared []App
	for i := range apps {
		a := apps[i]
		if _, short, ok := strings.Cut(a.Name, "/"); ok && a.Owner != nil && *a.Owner == caller {
			mine = append(mine, App{Name: short, Display: a.Display, BundleID: a.BundleID, Path: a.Path})
		}
		if a.Shared {
			shared = append(shared, a)
		}
	}
	if app, ok := resolveIn(mine, bare, want, contains); ok {
		return byPath(apps, app.Path), true
	}
	return resolveIn(shared, bare, want, contains)
}

// byPath is the app listed at path.
func byPath(apps []App, path string) App {
	for i := range apps {
		if apps[i].Path == path {
			return apps[i]
		}
	}
	return App{}
}

// resolveIn is frostline_human._resolve_in: the one app named exactly so, else the one whose name, display name or bundle id
// folds to the same text, else (when contains) the one whose name holds it.
func resolveIn(apps []App, bare, want string, contains bool) (App, bool) {
	var exact []App
	for i := range apps {
		if apps[i].Name == bare {
			exact = append(exact, apps[i])
		}
	}
	if len(exact) == 1 {
		return exact[0], true
	}
	keys := []func(*App) string{
		func(a *App) string { return a.Name },
		func(a *App) string { return a.Display },
		func(a *App) string { return deref0(a.BundleID) },
	}
	for _, key := range keys {
		var hits []App
		for i := range apps {
			if v := key(&apps[i]); v != "" && Norm(v) == want {
				hits = append(hits, apps[i])
			}
		}
		if len(hits) == 1 {
			return hits[0], true
		}
	}
	if !contains {
		return App{}, false
	}
	var hits []App
	for i := range apps {
		if want != "" && strings.Contains(Norm(apps[i].Name), want) {
			hits = append(hits, apps[i])
		}
	}
	if len(hits) == 1 {
		return hits[0], true
	}
	return App{}, false
}

func deref0(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
