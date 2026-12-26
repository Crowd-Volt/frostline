package lifecycleverbs

import (
	"cmp"
	"context"
	"slices"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/service"
)

// builds is an answer's `build`, for a program: a device that was up keeps the build it runs, which need not be the one that was added last.
type builds struct {
	Runs  string `json:"runs"`  // the signature of the build on the device
	Filed string `json:"filed"` // and of the one that is filed now
	Same  bool   `json:"same"`
}

// twoBuilds is a device that is up, beside the build of its app that is filed now.
type twoBuilds struct {
	now *ports.AppAdded // the filed one, held: let go of it
	// later is why the filed one cannot run on the iOS of the device, else nil; start is how it is started
	later  func(start ports.Starting) *ports.AppError
	own    ownBuild // what the device runs, with the filed one's name to start it by
	device string
	name   string // the filed one's, in the registry
	filed  string // the filed one's signature, as people read it
	runs   string // both, a sentence without its end
	builds builds
	dev    bool // the device takes a new build while it is up (up --dev, or the services)
}

// compare looks which build of its app the device runs, and which one is filed under the name that asked gives ("" is the app's own). nil
// when that name means another app or none, and when it cannot be told.
func (h *Up) compare(ctx context.Context, device, asked string) *twoBuilds {
	r := h.read(ctx, device)
	if r == nil || h.Add == nil || h.Add.Store == nil || terminal(str(r.doc, "state")) {
		return nil
	}
	b := &twoBuilds{own: recordedBuild(r.doc), device: device}
	if !b.own.filedIn(h.AppsDir) || b.own.Signature == "" {
		return nil
	}
	app, _ := r.doc["app"].(map[string]any)
	path, filed := h.meant(asked, &b.own, str(app, "display")), ""
	for range 3 { // another build may be filed there while this one is read
		if b.now = h.Add.Store.HoldFiled(path); b.now == nil || bundleOf(b.now.Info) != b.own.Bundle {
			letGo(b.now)
			return nil
		}
		if filed = h.Add.Store.Signature(b.now); filed != "" {
			break
		}
		letGo(b.now)
	}
	if filed == "" {
		return nil
	}
	b.own.Filed, b.filed = b.now.Build, shortSignature(filed)
	b.builds = builds{Runs: b.own.Signature, Filed: filed, Same: filed == b.own.Signature}
	b.name, _ = relOf(h.AppsDir, path)
	who, as := device, ""
	if device == "" || device == soloKey {
		b.device, who = "", "the device"
	}
	own, _ := relOf(h.AppsDir, b.own.Path)
	if own != b.name {
		as = "as " + b.name + " "
	}
	b.runs = who + " runs build " + shortSignature(b.own.Signature) + " of " + own + ", and " + b.filed + " is filed " + as + "now"
	tokens := strings.Split(str(r.doc, "variant"), "+")
	b.dev = slices.Contains(tokens, "device") || slices.Contains(tokens, "services")
	b.later = func(start ports.Starting) *ports.AppError {
		return h.Add.Store.CheckRuns(b.name, deref(runtimeOf(str(r.doc, "variant"))), start)
	}
	return b
}

// meant is the path of the filed app that a call asks for: the folder it filed, or what the registry answers for the name, as the launch
// asks it. A name that finds none or several there still means the app that runs when it is one of its own names (running_app_reply).
func (h *Up) meant(asked string, own *ownBuild, display string) string {
	if _, filed := relOf(h.AppsDir, asked); filed || asked == "" {
		return cmp.Or(asked, own.Path)
	}
	if h.Apps != nil {
		if apps, err := h.Apps(); err == nil {
			if hit, ok := lifecycle.ResolveApp(apps, asked, "", true); ok {
				return hit.Path
			}
		}
	}
	name := lifecycle.Norm(strings.TrimSuffix(asked, ".app"))
	for _, runs := range []string{appName(own.Path), display, own.Bundle} {
		if name != "" && name == lifecycle.Norm(runs) {
			return own.Path
		}
	}
	return ""
}

// again is the end of the sentence: how the filed build is started on that device, in the words of a script or of a shell. It is no command to
// run: a device that was up before this call may be somebody else's work.
func (b *twoBuilds) again(c *service.Request) string {
	if b.dev && !c.RunOwnerOnly && b.later(startsUp) == nil {
		return "; to start that one, if this device is yours: relaunch --app " + nextstep.ShellQuote(b.name)
	}
	return b.afterDown(c)
}

func (b *twoBuilds) afterDown(c *service.Request) string {
	on := "" // the iOS it needs, when that is another one
	refusal := b.later(func(_ string, flag ...string) nextstep.Step {
		on = strings.Join(append([]string{" with"}, flag...), " ")
		return nextstep.Step{}
	})
	if refusal != nil && on == "" { // no iOS of this machine runs it
		return "; to start that one: " + refusal.Step.Said("").Hint
	}
	if c.RunOwnerOnly { // a script or an agent: the device is its own
		return "; to start that one: d.down(), then this up again" + on
	}
	return "; to start that one, take the device down if you started it, then give this up again" + on
}

// sayBuild is what an up that started nothing, as its device is up already, says of the build on it: which one that is and which one is
// filed, and, when they differ, a sentence with the way to the filed one. Whoever just built and added the app takes what is on the
// screen for the new one. asked is the filed folder or the name the call gave; nothing is said when that is another app.
func (h *Up) sayBuild(ctx context.Context, c *service.Request, device, asked string) (both *builds, older string) {
	b := h.compare(ctx, cmp.Or(device, soloKey), asked)
	if b == nil {
		return nil, ""
	}
	defer letGo(b.now)
	if b.builds.Same {
		return &b.builds, ""
	}
	return &b.builds, b.runs + b.again(c)
}
