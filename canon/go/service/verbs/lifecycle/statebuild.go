package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"io"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/flowplan"
	"frostline/domain/lifecycle"
	"frostline/schema"
	"frostline/service"
)

// Which build an up --state starts. A kept run names the build it ran on, not the tree: its app may have been built again since,
// and another app may have its name (every Flutter app is a Runner.app).

// runsApp is the context the run's app is started with: what is filed now under the name, when that is still the same app; the
// run's very build, when another app has the name or none and a copy of it is left; else a refusal. The copy is measured here against
// the runtime of this launch (a setup key, "" the default one), as the launch itself measures what has the name. release lets go of the
// build once the launch has it; took says when that is not what lies under the name. A run that names no build (an older core's) goes by
// the name.
func (h *Up) runsApp(ctx context.Context, device, runtime string, run *flowRun, took *reached) (start context.Context, release func(),
	f *service.Failure) {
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
		again := "frostline --device " + device + " up --state " + string(took.Run) + ":" + took.State
		if refusal := h.Add.Store.CopyRuns(own.Copy, own.Path, runtime, again); refusal != nil { // the run was on a later iOS
			letCopy()
			return nil, nil, cliFail(refusal.Class, refusal.What, map[string]any{"why": refusal.Why, "next": refusal.Next})
		}
		took.OwnCopy = ownCopySaid(&own, there)
		return startingOwn(ctx, &own), letCopy, nil
	}
	fields := map[string]any{"next": "frostline app add PATH   (the folder of " + own.Bundle + "), then this up again"}
	if there != "" {
		fields["filed_now"] = there
	}
	return nil, nil, cliFail("not-found", "flow run "+string(run.ID)+" ran "+own.Bundle+", but "+
		liesThere(&own, there)+", and the build of the run is not on this machine any more; nothing was started", fields)
}

// liesThere says what lies under own's name now, an app of the bundle id there ("" for none).
func liesThere(own *ownBuild, there string) string {
	if there == "" {
		return "nothing is filed as " + appName(own.Path) + " now"
	}
	return there + " is filed as " + appName(own.Path) + " now"
}

// ownCopySaid tells whoever just built the app under own's name that the device runs another one.
func ownCopySaid(own *ownBuild, there string) string {
	return liesThere(own, there) + "; this is the run's own app, " + own.Bundle + ", from its copy"
}

// outdated is why a paused copy of a state is not taken: its app was filed again after the copy was launched, and the caller, who
// may just have changed the code, would be given the old one ("" when it may be taken). own says when another app, or none, has its
// name by now (reached.own_copy).
func (h *Up) outdated(rec *atStateRecord) (why, own string) {
	var app ownBuild
	if json.Unmarshal(rec.App, &app) != nil || h.Add == nil || h.Add.Store == nil || !app.filedIn(h.AppsDir) {
		return "", ""
	}
	now := h.Add.Store.HoldFiled(app.Path)
	if now == nil {
		return "", ownCopySaid(&app, "")
	}
	defer letGo(now)
	if there := bundleOf(now.Info); there != app.Bundle {
		return "", ownCopySaid(&app, there)
	}
	if !now.At.After(time.UnixMicro(int64(rec.Up*1e6))) || app.Signature != "" && h.Add.Store.Signature(app.Path) == app.Signature {
		return "", ""
	}
	return appName(app.Path) + " was filed again since it was launched", ""
}

// takeFiled looks whether a device that was up already runs another build of its app than the one that is filed now: whoever built and added
// that one wants to see it at the state. A flow that starts the app anew anyway gets it, as by `relaunch --app`: taken, the app was just
// started. Else the device keeps its build, as somebody may be in the middle of something. Never silently (reached.newer_build).
func (h *Up) takeFiled(ctx context.Context, c *service.Request, plan *flowplan.Plan, step int, took *reached) (taken bool, f *service.Failure) {
	device := string(c.Device)
	r := h.read(ctx, device)
	if r == nil || h.Add == nil || h.Add.Store == nil {
		return false, nil
	}
	own := recordedBuild(r.doc)
	if !own.filedIn(h.AppsDir) || own.Signature == "" {
		return false, nil
	}
	now := h.Add.Store.HoldFiled(own.Path)
	if now == nil {
		return false, nil
	}
	defer letGo(now)
	filed := h.Add.Store.Signature(own.Path)
	if bundleOf(now.Info) != own.Bundle || filed == "" || filed == own.Signature {
		return false, nil
	}
	name, _ := relOf(h.AppsDir, own.Path)
	runs := device + " runs build " + shortSignature(own.Signature) + " of " + name + ", and " + shortSignature(filed) + " is filed now"
	again := "; to start that one: frostline --device " + device + " down, then this up again"
	tokens := strings.Split(str(r.doc, "variant"), "+")
	dev := slices.Contains(tokens, "device") || slices.Contains(tokens, "services")
	if step < 1 || !plan.StartsAnew(own.Bundle) || h.State.Relaunch == nil {
		if dev {
			again = "; to start that one: frostline --device " + device + " relaunch --app " + lifecycle.ShellQuote(name)
		}
		took.NewerBuild = runs + again
		return false, nil
	}
	own.Filed = now.Build
	f = h.State.relaunch(startingOwn(ctx, &own), c, name)
	switch {
	case f == nil:
		took.NewerBuild = device + " ran build " + shortSignature(own.Signature) + " of " + name + "; started " + shortSignature(filed) + ", which is filed now"
		return true, nil
	case f.Class == service.ClassUsage && !dev: // no device host: its services go down with the app
		took.NewerBuild = runs + "; a device takes a new build while it is up only when it was started with --dev" + again
		return false, nil
	case f.Class == service.ClassUsage || f.Class == service.ClassUnsupported || f.Public() == "metal-mismatch": // refused as well, before anything was touched
		took.NewerBuild = runs + ", which this device cannot be given (" + f.Message + ")" + again
		return false, nil
	}
	return false, cliFail("launch-failed", "build "+shortSignature(filed)+" of "+name+", which is filed now, did not start on "+device+": "+f.Message,
		map[string]any{"device": device, "next": cmp.Or(f.Next, "frostline --device "+device+" look")})
}

// relaunch is `relaunch --app` of the caller's device with the build that ctx names.
func (u *UpState) relaunch(ctx context.Context, c *service.Request, app string) *service.Failure {
	raw, err := json.Marshal(&schema.RelaunchArgs{App: &app})
	var args service.Args
	if err == nil {
		args, err = u.DecodeRelaunch(raw)
	}
	if err != nil {
		return failureOf(err)
	}
	inner := *c // its answer comes back as the reply's result: this call answers once, with reached
	inner.Args, inner.Reply, inner.Stdout, inner.InputFile = args, wire.ReplyTyped, io.Discard, nil
	reply, err := u.Relaunch(ctx, &inner)
	if err != nil {
		return failureOf(err)
	}
	if reply.Err != nil {
		return service.FailureOf("relaunch", reply.Err)
	}
	return nil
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
