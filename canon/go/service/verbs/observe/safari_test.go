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
