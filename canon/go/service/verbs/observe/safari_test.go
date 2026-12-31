package observeverbs

import (
	"context"
	"encoding/json"
	"testing"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// A web link that an app opens takes the app's place with Safari: a page has no more of the machine than the app had.
func TestSafariHasTheLocalhostOfTheAppItReplaces(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string][2]bool{"lean+ownlocalhost": {true, false}, "machinelocalhost": {false, true}, "lean": {}} {
		var up *schema.UpArgs
		pages := &service.Lent{}
		pages.LendLaunch(func(_ context.Context, c *service.Request) (service.Reply, error) {
			up, _ = service.TypedArguments(c.Args).(*schema.UpArgs)
			if !c.StandsIn {
				t.Error("Safari in an app's place counts as somebody's word about Safari")
			}
			return service.Reply{Result: json.RawMessage(`{"ok":true,"session":"s2"}`)}, nil
		}, func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Result: json.RawMessage(`{"ok":true}`)}, nil
		})
		next, refusal := (&Safari{Pages: pages}).Switch(t.Context(), &service.Request{}, &ports.URLSession{ID: "s1", Variant: variant})
		if refusal != nil || next != "s2" || up == nil {
			t.Fatalf("%s: %q %+v %+v", variant, next, refusal, up)
		}
		got := [2]bool{up.OwnLocalhost != nil && *up.OwnLocalhost, up.MachineLocalhost != nil && *up.MachineLocalhost}
		if got != want || up.Variant == nil || *up.Variant != "webkit" {
			t.Errorf("%s: %v %+v", variant, got, up)
		}
	}
}

// The phone that a link was opened on is the phone that Safari comes up on: the same type and the same iOS.
func TestSafariComesUpOnTheSamePhone(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ variant, kind, runtime string }{
		{"lean+devicetype.iphone-air+runtime.ios-27.2-24B8117-arm64", "iphone-air", "ios-27.2-24B8117-arm64"},
		{"devicetype.iphone-air", "iphone-air", ""},
		{"runtime.ios-27.2-24B8117-arm64", "", "ios-27.2-24B8117-arm64"},
		{"lean", "", ""},
	} {
		var up *schema.UpArgs
		pages := &service.Lent{}
		pages.LendLaunch(func(_ context.Context, c *service.Request) (service.Reply, error) {
			up, _ = service.TypedArguments(c.Args).(*schema.UpArgs)
			return service.Reply{Result: json.RawMessage(`{"ok":true,"session":"s2"}`)}, nil
		}, func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Result: json.RawMessage(`{"ok":true}`)}, nil
		})
		if _, refusal := (&Safari{Pages: pages}).Switch(t.Context(), &service.Request{}, &ports.URLSession{ID: "s1", Variant: c.variant}); refusal != nil || up == nil {
			t.Fatalf("%s: %+v %+v", c.variant, refusal, up)
		}
		for what, is := range map[string][2]*string{"device type": {up.DeviceType, &c.kind}, "iOS": {up.Runtime, &c.runtime}} {
			if got, want := is[0], *is[1]; (got == nil) != (want == "") || got != nil && *got != want {
				t.Errorf("%s: %s %v, want %q", c.variant, what, got, want)
			}
		}
	}
}

// A phone with two screens is folded behind the link as it was, also when somebody folds it while the app is being stopped.
func TestSafariComesUpFoldedAsTheAppWas(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ before, stopped, want string }{
		{"half", "half", "half"},
		{"half", "open", "open"}, // folded while it stopped
		{"half", "", "half"},     // its folder went with it
		{"", "", ""},             // a phone with one screen
	} {
		now := c.before
		var up *schema.UpArgs
		pages := &service.Lent{}
		pages.LendLaunch(func(_ context.Context, c *service.Request) (service.Reply, error) {
			up, _ = service.TypedArguments(c.Args).(*schema.UpArgs)
			return service.Reply{Result: json.RawMessage(`{"ok":true,"session":"s2"}`)}, nil
		}, func(context.Context, *service.Request) (service.Reply, error) {
			now = c.stopped
			return service.Reply{Result: json.RawMessage(`{"ok":true}`)}, nil
		})
		session := &ports.URLSession{ID: "s1", Posture: func(context.Context) string { return now }}
		if _, refusal := (&Safari{Pages: pages}).Switch(t.Context(), &service.Request{}, session); refusal != nil || up == nil {
			t.Fatalf("%+v: %+v %+v", c, refusal, up)
		}
		if got := up.Posture; (got == nil) != (c.want == "") || got != nil && *got != c.want {
			t.Errorf("%+v: posture %v", c, got)
		}
	}
}
