package lifecycleverbs

import (
	"cmp"
	"context"
	"slices"
	"strings"

	"frostline/domain/lifecycle"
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
	now    *ports.AppAdded // the filed one, held: let go of it
	own    ownBuild        // what the device runs, with the filed one's name to start it by
	device string
	name   string // the app's, in the registry
	filed  string // the filed one's signature, as people read it
	runs   string // both, a sentence without its end
	builds builds
	dev    bool // the device takes a new build while it is up (up --dev, or the services)
}

// compare looks which build of its app the device runs and which one is filed now: nil when another app or none has the name, and when it
// cannot be told.
func (h *Up) compare(ctx context.Context, device string) *twoBuilds {
	r := h.read(ctx, device)
	if r == nil || h.Add == nil || h.Add.Store == nil || terminal(str(r.doc, "state")) {
		return nil
	}
	b := &twoBuilds{own: recordedBuild(r.doc), device: device}
	if !b.own.filedIn(h.AppsDir) || b.own.Signature == "" {
		return nil
	}
	if b.now = h.Add.Store.HoldFiled(b.own.Path); b.now == nil {
		return nil
	}
	filed := h.Add.Store.Signature(b.own.Path)
	if bundleOf(b.now.Info) != b.own.Bundle || filed == "" {
		letGo(b.now)
		return nil
	}
	b.own.Filed, b.filed = b.now.Build, shortSignature(filed)
	b.builds = builds{Runs: b.own.Signature, Filed: filed, Same: filed == b.own.Signature}
	b.name, _ = relOf(h.AppsDir, b.own.Path)
	who := device
	if device == "" || device == soloKey {
		b.device, who = "", "the device"
	}
	b.runs = who + " runs build " + shortSignature(b.own.Signature) + " of " + b.name + ", and " + b.filed + " is filed now"
	tokens := strings.Split(str(r.doc, "variant"), "+")
	b.dev = slices.Contains(tokens, "device") || slices.Contains(tokens, "services")
	return b
}

// again is the end of the sentence: how the filed build is started on that device.
func (b *twoBuilds) again() string {
	if b.dev {
		return "; to start that one: frostline " + deviceWords(b.device) + "relaunch --app " + lifecycle.ShellQuote(b.name)
	}
	return b.afterDown()
}

func (b *twoBuilds) afterDown() string {
	return "; to start that one: frostline " + deviceWords(b.device) + "down, then this up again"
}

// sayBuild is what an up that started nothing, as its device is up already, says of the build on it: which one that is and which one is
// filed, and, when they differ, a sentence with the way to the filed one. Whoever just built and added the app takes what is on the
// screen for the new one. asked is the filed folder or the name the call gave; nothing is said of an app it did not ask for.
func (h *Up) sayBuild(ctx context.Context, c *service.Request, device, asked string) (both *builds, older string) {
	b := h.compare(ctx, cmp.Or(device, soloKey))
	if b == nil {
		return nil, ""
	}
	defer letGo(b.now)
	switch {
	case asked != b.own.Path && asked != b.own.Bundle && !strings.EqualFold(strings.TrimSuffix(asked, ".app"), b.name):
		return nil, ""
	case b.builds.Same:
		return &b.builds, ""
	case c.RunOwnerOnly: // a script or an agent
		return &b.builds, b.runs + "; to start that one: d.down(), then this up again"
	}
	return &b.builds, b.runs + b.again()
}
