package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"path/filepath"
	"time"

	"frostline/service"
)

// Which build an up --state starts. A kept run names the build it ran on, not the tree: its app may have been built again since,
// and another app may have its name (every Flutter app is a Runner.app).

// runsApp is the context the run's app is started with: what is filed now under the name, when that is still the same app; the
// run's very build, when another app has the name or none and a copy of it is left; else a refusal. release lets go of the build
// once the launch has it. A run that names no build (an older core's) goes by the name.
func (h *Up) runsApp(ctx context.Context, run *flowRun) (start context.Context, release func(), f *service.Failure) {
	own := run.Build
	if !own.filedIn(h.AppsDir) || own.Bundle == "" || h.Add == nil || h.Add.Store == nil {
		return ctx, func() {}, nil
	}
	there := ""
	if now := h.Add.Store.HoldFiled(own.Path); now != nil {
		if there = bundleOf(now.Info); there == own.Bundle {
			own.Filed = now.Build
			return startingOwn(ctx, &own), func() { letGo(now) }, nil
		}
		letGo(now)
	}
	if letCopy, left := h.Add.Store.HoldCopy(ctx, own.Copy, own.Receipt); left {
		return startingOwn(ctx, &own), letCopy, nil
	}
	name, fields := appName(own.Path), map[string]any{"next": "frostline app add PATH   (the folder of " + own.Bundle + "), then this up again"}
	lies := "nothing is filed as " + name + " now"
	if there != "" {
		lies, fields["filed_now"] = "what is filed as "+name+" now is "+there, there
	}
	return nil, nil, cliFail("not-found", "flow run "+string(run.ID)+" ran "+own.Bundle+", but "+lies+
		", and the build of the run is not on this machine any more; nothing was started", fields)
}

// outdated is why a paused copy of a state is not taken: its app was filed again after the copy was launched, and the caller, who
// may just have changed the code, would be given the old one ("" when it may be taken).
func (h *Up) outdated(rec *atStateRecord) string {
	var app ownBuild
	if json.Unmarshal(rec.App, &app) != nil || h.Add == nil || h.Add.Store == nil || !app.filedIn(h.AppsDir) {
		return ""
	}
	now := h.Add.Store.HoldFiled(app.Path)
	if now == nil {
		return ""
	}
	defer letGo(now)
	if bundleOf(now.Info) != app.Bundle || !now.At.After(time.UnixMicro(int64(rec.Up*1e6))) {
		return ""
	}
	return appName(app.Path) + " was filed again since it was launched"
}

// otherBuild says that app, which the device runs, is not the build the run ran on; "" when it is, or when either is not known.
func otherBuild(run *flowRun, app map[string]any) string {
	ran, runs := run.Build.Signature, str(app, "signature")
	if ran == "" || runs == "" || ran == runs {
		return ""
	}
	name := cmp.Or(str(app, "app_name"), filepath.Base(str(app, "source")))
	return "not the build of the run: the run had " + shortSignature(ran) + ", " + name + " is " + shortSignature(runs) + " now"
}

func shortSignature(s string) string { return s[:min(len(s), 12)] }
