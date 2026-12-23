package hostfacts

import (
	"testing"

	"frostline/adapters/ctrl"
)

// The processes that draw above the app are asked for the same look as the app.
func TestAHostedProcessIsAskedForTheSameLook(t *testing.T) {
	t.Parallel()
	for want, look := range map[string]ctrl.Look{"": {}, "all": {All: true}, " hit": {Hit: true}, "all hit": {All: true, Hit: true}, " on=7": {Reader: 7}} {
		if got := hostedLook(look); got != want {
			t.Errorf("%+v: %q, want %q", look, got, want)
		}
	}
}
