package observe

import (
	"reflect"
	"strings"
	"testing"

	"frostline/domain/nextstep"
)

// A screen of two processes misses what either of them misses, whichever is joined to the other.
func TestAScreenOfTwoReadsMissesWhatEitherMisses(t *testing.T) {
	t.Parallel()
	slow := TreeCut{Slow: true, Parts: []string{"Shop.List"}, RetryS: 4}
	for name, tc := range map[string]struct{ a, b, want TreeCut }{
		"no time and slow": {TreeCut{Unfinished: true}, slow, TreeCut{Unfinished: true, Slow: true, Parts: []string{"Shop.List"}, RetryS: 4}},
		"a rest and slow":  {TreeCut{Rest: true}, slow, TreeCut{Rest: true, Slow: true, Parts: []string{"Shop.List"}, RetryS: 4}},
		"limits and time":  {TreeCut{Limits: true, CapNodes: 5000}, TreeCut{Unfinished: true}, TreeCut{Limits: true, CapNodes: 5000, Unfinished: true}},
	} {
		for _, got := range []*TreeCut{tc.a.Join(&tc.b), tc.b.Join(&tc.a)} {
			if !reflect.DeepEqual(*got, tc.want) {
				t.Errorf("%s: %+v", name, *got)
			}
		}
	}
	var whole *TreeCut
	if whole.Join(nil) != nil || whole.Join(&slow) != &slow || slow.Join(whole) != &slow {
		t.Error("a whole read adds nothing")
	}
}

// A screen read in several looks misses what each of them left out, and is whole when the last one came to its end.
func TestAScreenReadInSeveralLooks(t *testing.T) {
	t.Parallel()
	top := &TreeCut{Unfinished: true}
	slow := &TreeCut{Slow: true, Unfinished: true, Parts: []string{"B", "A"}, RetryS: 2}
	middle, end := &TreeCut{Rest: true, Unfinished: true}, &TreeCut{Rest: true}
	slowEnd := &TreeCut{Rest: true, Slow: true, Parts: []string{"A"}, RetryS: 9}
	for name, tc := range map[string]struct {
		want  *TreeCut
		looks []*TreeCut
	}{
		"two looks":                  {nil, []*TreeCut{top, end}},
		"three looks":                {nil, []*TreeCut{top, middle, end}},
		"not at the end yet":         {top, []*TreeCut{top, middle}},
		"a slow part in the last":    {&TreeCut{Slow: true, Parts: []string{"A"}, RetryS: 9}, []*TreeCut{top, slowEnd}},
		"a slow part in both":        {&TreeCut{Slow: true, Parts: []string{"A", "B"}, RetryS: 9}, []*TreeCut{slow, slowEnd}},
		"the first gave no answer":   {end, []*TreeCut{nil, end}},
		"nor did the look before it": {end, []*TreeCut{nil, middle, end}},
	} {
		got := tc.looks[0]
		for _, rest := range tc.looks[1:] {
			got = got.With(rest)
		}
		if !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: %+v", name, got)
		}
	}
	if top.Rest || !reflect.DeepEqual(slow.Parts, []string{"B", "A"}) {
		t.Error("the cut of a look was changed")
	}
	if !end.IsRest() || top.IsRest() || (*TreeCut)(nil).IsRest() || !strings.Contains(end.Unread(), "only what the last one had no time for") {
		t.Errorf("a rest is no screen: %q", end.Unread())
	}
}

// What an answer promises: a slow part comes back at the earliest then, since several take turns; and that a look goes on is said only of
// the searches that do.
func TestTheWordsPromiseNoMoreThanIsTrue(t *testing.T) {
	t.Parallel()
	for _, cut := range []TreeCut{{Slow: true, RetryS: 3}, {Unfinished: true}, {Slow: true, Unfinished: true, RetryS: 3}} {
		words := func(step nextstep.Step) string { return strings.Join(step.Said("d1").Lines(), "\n") }
		_, seen := cut.Words()
		look, search := words(seen), words(cut.SearchStep("X"))
		gone := words(cut.GoneStep(func(options ...string) nextstep.Step {
			return Asking("wait", "X", append([]string{"--gone"}, options...)...)
		}))
		for _, words := range []string{look, gone, search} {
			if strings.Contains(words, "read again in 3 s") != cut.Slow || strings.Count(words, "at the earliest") != strings.Count(words, "read again in") ||
				strings.Contains(words, "left out until") || strings.Contains(words, "each look goes on") {
				t.Errorf("%+v: %q", cut, words)
			}
		}
		if strings.Contains(gone, "reads on") || strings.Contains(search, "reads on") != cut.Unfinished || cut.Unfinished && !strings.Contains(look, "a wait for a label searches all of it") {
			t.Errorf("%+v: %q, %q, %q", cut, look, gone, search)
		}
	}
}
