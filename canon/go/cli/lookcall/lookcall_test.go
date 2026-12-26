package lookcall

import (
	"testing"

	"frostline/domain/nextstep"
)

// A failure of the front's own names the phone of the call; one that the core wrote stays as the core wrote it.
func TestAFailureNamesThePhoneOfTheCall(t *testing.T) {
	for name, tc := range map[string]struct {
		failure *Failure
		want    string
	}{
		"the front's own": {Usage(nextstep.Frostline("look"), "no"), "frostline --device d1 look"},
		"the core's":      {&Failure{Kind: "busy", said: nextstep.Said{Next: "frostline --device d2 status"}, Next: nextstep.Frostline("look"), Code: 4}, "frostline --device d2 status"},
	} {
		var got nextstep.Said
		front := &Front{Device: "d1", Refuse: func(_, _ string, next nextstep.Said, code int) int { got = next; return code }}
		if code := tc.failure.End(front); code != tc.failure.Code || got.Next != tc.want {
			t.Errorf("%s: exit %d, %+v", name, code, got)
		}
	}
}

// A picture that could not be saved goes to the folder of the caller, unless that is where it could not be saved.
func TestAPictureThatWasNotSavedGoesElsewhere(t *testing.T) {
	if got := Elsewhere(true).Said("d1"); got.Next != "frostline --device d1 look --out frostline-screen.png" || got.Hint == "" {
		t.Errorf("the caller's folder takes one: %+v", got)
	}
	if got := Elsewhere(false).Said("d1"); got.Next != "" || got.Hint == "" {
		t.Errorf("the caller's folder takes none: %+v", got)
	}
}
