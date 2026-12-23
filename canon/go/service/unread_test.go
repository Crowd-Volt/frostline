package service

import (
	"testing"

	"frostline/domain/locator"
	"frostline/domain/observe"
)

// What two screens prove when a part of them was not read: nothing that the missing part may explain.
func TestWhatTwoScreensProveWhenAPartWasNotRead(t *testing.T) {
	t.Parallel()
	ranOut := &observe.TreeCut{Unfinished: true}
	slow := func(parts ...string) *observe.TreeCut { return &observe.TreeCut{Slow: true, Parts: parts} }
	both := &observe.TreeCut{Unfinished: true, Slow: true, Parts: []string{"Shop.Map"}}
	for name, tc := range map[string]struct {
		before, after *observe.TreeCut
		want          locator.NavEvidence
	}{
		"both read whole":                          {nil, nil, locator.NavAll},
		"only the first":                           {nil, ranOut, locator.NavCame},
		"only the second":                          {slow("Shop.Map"), nil, locator.NavWent},
		"both ran out of time":                     {ranOut, ranOut, locator.NavSwaps},
		"the same slow part":                       {slow("Shop.Map"), slow("Shop.Map"), locator.NavSwaps},
		"the same slow part, and one ran out":      {slow("Shop.Map"), both, locator.NavSwaps},
		"another slow part":                        {slow("Shop.Map"), slow("Shop.List"), locator.NavNothing},
		"one part more":                            {slow("Shop.Map"), slow("Shop.List", "Shop.Map"), locator.NavNothing},
		"one ran out, the other left out a part":   {ranOut, slow("Shop.Map"), locator.NavNothing},
		"a slow part that nobody named":            {slow(), slow(), locator.NavNothing},
		"more on the screen than one read keeps":   {&observe.TreeCut{Limits: true}, &observe.TreeCut{Limits: true}, locator.NavNothing},
		"the rest of a screen, not one of its own": {ranOut, &observe.TreeCut{Unfinished: true, Rest: true}, locator.NavNothing},
	} {
		if got := NavEvidence(tc.before, tc.after); got != tc.want {
			t.Errorf("%s: %d, want %d", name, got, tc.want)
		}
	}
}
