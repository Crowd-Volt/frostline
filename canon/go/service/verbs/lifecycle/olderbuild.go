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

// olderBuild is a device that is up with another build of its app than the one that is filed now.
type olderBuild struct {
	now    *ports.AppAdded // the filed one, held: let go of it
	own    ownBuild        // what the device runs, with the filed one's name to start it by
	device string
	name   string // the app's, in the registry
	filed  string // the filed one's signature, as people read it
	runs   string // both, a sentence without its end
	dev    bool   // the device takes a new build while it is up (up --dev, or the services)
}

// older looks whether the device runs another build of its app than the one that is filed now: nil when it does not, when another app or
// none has the name, and when it cannot be told.
func (h *Up) older(ctx context.Context, device string) *olderBuild {
	r := h.read(ctx, device)
	if r == nil || h.Add == nil || h.Add.Store == nil || terminal(str(r.doc, "state")) {
		return nil
	}
	b := &olderBuild{own: recordedBuild(r.doc), device: device}
	if !b.own.filedIn(h.AppsDir) || b.own.Signature == "" {
		return nil
	}
	if b.now = h.Add.Store.HoldFiled(b.own.Path); b.now == nil {
		return nil
	}
	filed := h.Add.Store.Signature(b.own.Path)
	if bundleOf(b.now.Info) != b.own.Bundle || filed == "" || filed == b.own.Signature {
		letGo(b.now)
		return nil
	}
	b.own.Filed, b.filed = b.now.Build, shortSignature(filed)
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
func (b *olderBuild) again() string {
	if b.dev {
		return "; to start that one: frostline " + deviceWords(b.device) + "relaunch --app " + lifecycle.ShellQuote(b.name)
	}
	return b.afterDown()
}

func (b *olderBuild) afterDown() string {
	return "; to start that one: frostline " + deviceWords(b.device) + "down, then this up again"
}

// sayOlder is what an up that started nothing, as its device is up already, says when that one runs an older build of the app that was
// asked for ("" when it does not). Whoever just built and added the app takes what is on the screen for the new one. asked is the
// filed folder or the name the call gave.
func (h *Up) sayOlder(ctx context.Context, c *service.Request, device, asked string) string {
	b := h.older(ctx, cmp.Or(device, soloKey))
	if b == nil {
		return ""
	}
	defer letGo(b.now)
	switch {
	case asked != b.own.Path && asked != b.own.Bundle && !strings.EqualFold(strings.TrimSuffix(asked, ".app"), b.name):
		return ""
	case c.RunOwnerOnly: // a script or an agent
		return b.runs + "; to start that one: d.down(), then this up again"
	}
	return b.runs + b.again()
}
