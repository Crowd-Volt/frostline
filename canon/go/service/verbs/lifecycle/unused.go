package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
)

// unusedAfter is how long an account's app goes with no `up` or `test flow --app` (or since it was filed) before app list, doctor
// and add call it unused. noticeFor is how long after its owner is first told that an `app add` removes it. Team members filed a
// new name for each change of one app and left the old ones (43 copies, 8.5 GB): this takes the ones nobody launches away, never
// silently.
const (
	unusedAfter = 14 * 24 * time.Hour
	noticeFor   = 7 * 24 * time.Hour
)

// unusedSince is when the app was filed or last launched, or when the store began keeping launches, the latest; ok is false for an
// app that is never expired. Only an app this core's own add or upload filed is: one at the top of the registry with no recorded
// adder (the core runs as the installing account, and its add records none). An app filed for another account (apps/OWNER/, an
// older layout), one with a recorded adder (a team box's shared app) and one whose filing time could not be read are left alone,
// and so is every app while the store cannot say since when it keeps launches. A launch before that start (an older core's, after
// the upgrade from one) left no record: the app counts as launched then, never as unused for 14 days it may have been used every day.
func unusedSince(a *lifecycle.App) (time.Time, bool) {
	if !expirable(a) || a.Clock.Recorded.IsZero() {
		return time.Time{}, false
	}
	since := a.Clock.Filed
	for _, t := range []time.Time{a.Clock.Launched, a.Clock.Recorded} {
		if t.After(since) {
			since = t
		}
	}
	return since, true
}

// expirable is an app this core's own add or upload filed, with a filing time (unusedSince).
func expirable(a *lifecycle.App) bool {
	return a.Shared && a.Owner == nil && a.Clock != nil && !a.Clock.Filed.IsZero()
}

// markUnused sets Unused on every app no launch started for unusedAfter. When warn is set (a person reads the answer: human output,
// not JSON, which agents and scripts read), it also records the warning of those shown so for the first time: an add removes
// them noticeFor after that. A warning counts only when it was given unusedAfter or more after the app's last filing or launch,
// so one recorded by a list that raced an up or a new add of the app counts for nothing. A warning that could not be recorded is
// shown again next time, and its notice starts then: nothing is removed earlier than it says.
func (r *Reads) markUnused(ctx context.Context, apps []lifecycle.App, warn bool) {
	now := r.now() // before the records were read is not possible here (the caller read them); the 14-day rule above covers it
	var first []string
	for i := range apps {
		a := &apps[i]
		since, ok := unusedSince(a)
		if !ok || now.Sub(since) < unusedAfter {
			continue
		}
		warned := a.Clock.Warned
		if warned.Before(since.Add(unusedAfter)) { // never told, or told about an earlier filing or launch
			warned = now
			if warn {
				first = append(first, a.Name)
			}
		}
		a.Unused = &lifecycle.UnusedApp{Days: int(now.Sub(since) / (24 * time.Hour)), Since: utcSecond(since),
			ExpiresAt: utcSecond(warned.Add(noticeFor)), Next: nextstep.Frostline("up", a.Name).Said("").Next}
	}
	if len(first) > 0 && r.AppSeen != nil {
		_ = r.AppSeen.PutAppWarned(ctx, first, now) //nolint:errcheck // not recorded: shown again next time, see above
	}
}

func utcSecond(t time.Time) time.Time { return t.UTC().Truncate(time.Second) }

// stampLaunch records a launch on the registry app it started, so an add does not remove it as unused: the folder an upload filed
// (appPath), else the registry app the call named (target), else the app of the session at key (its record's app.source). A
// launch of a folder that is no registry app records nothing, and a record that cannot be written never fails the launch: the
// app is then shown as unused once more, and an up after that keeps it.
func (r *Reads) stampLaunch(ctx context.Context, store ports.AppStore, key, target, appPath string) {
	if r.AppSeen == nil || store == nil {
		return
	}
	entry, ok := "", false
	if appPath != "" {
		entry, ok = store.Locate(appPath)
	}
	if name := strings.TrimSuffix(target, ".app"); !ok && name != "" && !strings.HasPrefix(name, "/") && !strings.Contains(name, "..") {
		if _, found := store.Existing(name); found {
			entry, ok = name, true
		}
	}
	if !ok && key != "" && r.Sessions != nil {
		if docs, err := r.Sessions(ctx); err == nil {
			var doc struct {
				App struct {
					Source string `json:"source"`
				} `json:"app"`
			}
			if json.Unmarshal(docs[key], &doc) == nil && doc.App.Source != "" {
				entry, ok = store.Locate(doc.App.Source)
			}
		}
	}
	if ok {
		_ = r.AppSeen.PutAppLaunched(ctx, entry, r.now()) //nolint:errcheck // see above
		return
	}
	// A name `up` resolves loosely (a display name, a bundle id, part of a name): every app it could mean is stamped. A stamp only
	// keeps an app, so a few too many cost nothing, and the app the launch copies is never one an add removes meanwhile.
	for _, name := range r.appsNamedLike(target) {
		_ = r.AppSeen.PutAppLaunched(ctx, name, r.now()) //nolint:errcheck // see above
	}
}

// appsNamedLike is every expirable registry app (expirable) the Python `up` could pick for target
// (frostline_human.resolve_registry_app): one whose name, display name or bundle id folds (looseName) to target's fold, or whose
// folded name holds it. The runtime's own apps (Settings, Safari) and OWNER/NAME are not looked up.
func (r *Reads) appsNamedLike(target string) []string {
	switch looseName(target) { // as Python: the whole target, before ".app" comes off
	case "settings", "preferences", "iossettings", "safari":
		return nil
	}
	if target == "" || strings.Contains(target, "/") || r.Apps == nil {
		return nil
	}
	want := looseName(strings.TrimSuffix(target, ".app")) // empty for a name of no ASCII letter or digit, as in Python
	apps, err := r.Apps()
	if err != nil {
		return nil
	}
	var out []string
	for i := range apps {
		a := &apps[i]
		if !expirable(a) {
			continue
		}
		same := func(field string) bool { return field != "" && looseName(field) == want }
		if same(a.Name) || same(a.Display) || same(deref(a.BundleID)) || want != "" && strings.Contains(looseName(a.Name), want) {
			out = append(out, a.Name)
		}
	}
	return out
}

// unusedNames is the apps markUnused marked, for a line: each name with its days.
func unusedNames(apps []lifecycle.App) []string {
	var out []string
	for i := range apps {
		if apps[i].Unused != nil {
			out = append(out, fmt.Sprintf("%s (%d d)", apps[i].Name, apps[i].Unused.Days))
		}
	}
	return out
}

// unusedLine is the app list's note on an unused app.
func unusedLine(a *lifecycle.App) string {
	return fmt.Sprintf("  not launched for %d days: an app add after %s removes it   (frostline up %s keeps it)",
		a.Unused.Days, a.Unused.ExpiresAt.UTC().Format("2006-01-02 15:04Z"), lifecycle.ShellQuote(a.Name))
}

// expired is what an add did with the account's unused apps: the ones it removed (told at least noticeFor ago), the ones a live
// session runs (kept), the ones it could not remove, and the ones still on notice.
type expired struct {
	Removed, Running, Failed []string
	Notice                   []map[string]any
}

func (e *expired) into(res map[string]any) {
	if len(e.Removed)+len(e.Running)+len(e.Failed)+len(e.Notice) == 0 {
		return
	}
	notice := e.Notice
	if notice == nil {
		notice = []map[string]any{}
	}
	res["unused_apps"] = map[string]any{"removed": names(e.Removed), "running": names(e.Running), "not_removed": names(e.Failed),
		"notice": notice}
}

// expireUnused removes the apps of the added app's registry folder (the caller's own) that no launch started for unusedAfter and
// whose owner was told so at least noticeFor ago, by app list, doctor or an earlier add; it tells the owner of the others now
// (warn: a human-output call, see markUnused).
// keepAll (--keep all) removes none. The removal is the one retireCopies makes: under the install lock, only the folder listed,
// never one a live session runs.
func (h *Add) expireUnused(ctx context.Context, added *ports.AppAdded, keep int, warn bool) expired {
	out := expired{}
	if keep == keepAll || added == nil || h.Apps == nil {
		return out
	}
	dir := filepath.Dir(added.Path)
	folders := h.folderIdentities(dir)
	apps, err := h.Apps()
	if err != nil {
		return out
	}
	mine := apps[:0:0]
	for i := range apps {
		if filepath.Dir(apps[i].Path) == dir && apps[i].Path != added.Path {
			mine = append(mine, apps[i])
		}
	}
	h.markUnused(ctx, mine, warn)
	now := h.now()
	for i := range mine {
		a := &mine[i]
		info, listed := folders[a.Path]
		rel, inside := relOf(h.AppsDir, a.Path)
		if a.Unused == nil || !listed || !inside || !info.IsDir() {
			continue
		}
		if now.Before(a.Unused.ExpiresAt) {
			out.Notice = append(out.Notice, map[string]any{"name": a.Name, "days": a.Unused.Days, "expires_at": a.Unused.ExpiresAt})
			continue
		}
		if ctx.Err() != nil { // the caller is gone: the rest wait for the next add
			break
		}
		launched := a.Clock.Launched
		// Under the install lock, the record is read again: an up that stamped the app since the listing (it stamps before it
		// copies the app, and its copy holds the lock shared) keeps it. A record that cannot be read keeps it too.
		still := func() bool {
			if h.AppSeen == nil {
				return true
			}
			at, readErr := h.AppSeen.AppLaunched(ctx, rel)
			return readErr == nil && at.Equal(launched) // any new stamp, even one behind a clock step
		}
		switch h.removeListed(ctx, olderCopy{info: info, still: still, name: a.Name, path: a.Path, rel: rel}) {
		case removedIt:
			out.Removed = append(out.Removed, a.Name)
		case keptRunning:
			out.Running = append(out.Running, a.Name)
		case removeFailed:
			out.Failed = append(out.Failed, a.Name)
		case goneSince: // gone, filed again or launched since the listing: not an unused app any more
		}
	}
	return out
}

// expiredLines says what an add did with the account's unused apps.
func expiredLines(o map[string]any) []string {
	u, _ := o["unused_apps"].(map[string]any)
	if u == nil {
		return nil
	}
	removed, _ := u["removed"].([]string)
	running, _ := u["running"].([]string)
	failed, _ := u["not_removed"].([]string)
	notice, _ := u["notice"].([]map[string]any)
	var lines []string
	if len(removed) > 0 {
		lines = append(lines, fmt.Sprintf("  Removed %s not launched for 14 days (warned at least a week ago): %s",
			plural(len(removed), "unused app", "unused apps"), listed(removed)))
	}
	if len(running) > 0 {
		lines = append(lines, "  Unused but running, kept: "+listed(running))
	}
	if len(failed) > 0 {
		lines = append(lines, "  Unused, not removed: "+listed(failed)+"   (frostline app remove NAME)")
	}
	if len(notice) > 0 {
		var on []string
		for _, n := range notice {
			at, _ := n["expires_at"].(time.Time)
			on = append(on, fmt.Sprintf("%v (after %s)", n["name"], at.UTC().Format("2006-01-02")))
		}
		lines = append(lines, "  Not launched for 14 days, removed by an add after the date: "+listed(on),
			"  To keep one: frostline up NAME   (or add with --keep all)")
	}
	return lines
}

// looseName is frostline_human.norm: lower case, letters and digits only ("Ice Cubes" and "ice-cubes" are "icecubes"). Python
// casefolds, so a few non-ASCII letters (ß as "ss") fold apart; such an up only misses the stamp before the launch, not the one after.
func looseName(s string) string {
	var b strings.Builder
	for _, c := range strings.ToLower(s) {
		if c >= 'a' && c <= 'z' || c >= '0' && c <= '9' {
			b.WriteRune(c)
		}
	}
	return b.String()
}
