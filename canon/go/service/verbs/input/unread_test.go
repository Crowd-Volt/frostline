package inputverbs

import (
	"bytes"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/settle"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service/journal"
	"frostline/service/tap"
)

// A tap's effect says "unknown" for what a part that was not read may explain.
func TestATapsEffectOnAScreenThatWasNotReadWhole(t *testing.T) {
	t.Parallel()
	yes, no := true, false
	cut := &observe.TreeCut{Unfinished: true}
	with := func(cut *observe.TreeCut, labels map[string]float64) *tap.Screen {
		screen := screenOf(labels)
		screen.Cut = cut
		return screen
	}
	shop := map[string]float64{"Tea": 300, "Milk": 360, "Bread": 420, "Salt": 480}
	for name, tc := range map[string]struct { //nolint:govet // read order
		before, after      *tap.Screen
		changed, navigated *bool
	}{
		"whole and the same":              {with(nil, shop), with(nil, shop), &no, &no},
		"whole and another":               {with(nil, shop), with(nil, map[string]float64{"Sum": 300, "Pay": 360}), &yes, &yes},
		"the second look ends sooner":     {with(cut, shop), with(cut, map[string]float64{"Tea": 300}), nil, nil},
		"other labels, and an end is cut": {with(cut, shop), with(cut, map[string]float64{"Sum": 300, "Pay": 360}), nil, nil},
		"the same labels, cut":            {with(cut, shop), with(cut, shop), nil, nil},
		"a new title, all read before":    {with(nil, shop), with(cut, map[string]float64{"Cart": 80}), &yes, &yes},
	} {
		effect := &tapEffect{}
		compareScreens(effect, tc.before, tc.after, nil, false)
		if !agree(effect.TreeChanged, tc.changed) || !agree(effect.Navigated, tc.navigated) {
			t.Errorf("%s: tree changed %v, navigated %v", name, spelled(effect.TreeChanged), spelled(effect.Navigated))
		}
		if (effect.Unjudged != "") != (tc.navigated == nil) {
			t.Errorf("%s: %q", name, effect.Unjudged)
		}
	}
}

func agree(a, b *bool) bool { return a == b || a != nil && b != nil && *a == *b }

func spelled(v *bool) any {
	if v == nil {
		return "unknown"
	}
	return *v
}

// A tap that seems to do nothing says so only of what it saw.
func TestANoteOfNoEffectSaysWhatWasNotRead(t *testing.T) {
	t.Parallel()
	cut := &observe.TreeCut{Slow: true, Parts: []string{"Shop.Map"}}
	seen := button(screenOf(map[string]float64{"Add": 500}), "Add", false)
	seen.Cut = cut
	missed := screenOf(map[string]float64{"Tea": 300})
	missed.Cut, missed.Elements = cut, []locator.Element{{Name: "Tea", Frame: [4]float64{0, 280, 402, 40}, Target: true}}
	for name, tc := range map[string]struct {
		screen   *tap.Screen
		hittable any
	}{"the target was read": {seen, true}, "the target was not read": {missed, "unknown"}} {
		clock := fake.NewClock(100)
		runner := tap.New(journal.New(fake.NewStore(0), clock), clock)
		result := &tap.Result{Receipt: domaintest.Receipt(), Settlement: settle.Settled}
		out := watchedEffect(t.Context(), runner, seenCall(t, clock, nil, tc.screen),
			&model.TapArgs{Point: model.Point{X: 200, Y: 500, Space: model.SpaceDisplay}}, result, tc.screen, false)
		if want := "no effect seen: the screen did not change, but part of the app was not read: Shop.Map answered too slowly"; out.Effect.Note != want {
			t.Errorf("%s: %q", name, out.Effect.Note)
		}
		if spelled(out.Effect.TargetHittable) != tc.hittable {
			t.Errorf("%s: hittable %v", name, spelled(out.Effect.TargetHittable))
		}
	}
}

// So it is for `tap --text`.
func TestATextFromTheEndNeedsTheWholeScreen(t *testing.T) {
	t.Parallel()
	nodes := screenOf(map[string]float64{"Save": 300}).Nodes
	nodes = append(nodes, nodes[0])
	text, last, first := "Save", int64(-1), int64(0)
	cut := &observe.TreeCut{Unfinished: true}
	for name, tc := range map[string]struct {
		index *int64
		cut   *observe.TreeCut
		want  int // -1: none
	}{"the last of all": {&last, nil, 1}, "the last of a part": {&last, cut, -1}, "the first of a part": {&first, cut, 0}, "any of a part": {nil, cut, 1}} {
		got, err := PickText(nodes, tc.cut, &schema.TapArgs{Text: &text, Index: tc.index})
		if (err != nil) != (tc.want < 0) || err == nil && got != tc.want {
			t.Errorf("%s: %d, %v", name, got, err)
		}
	}
}

// The record of an input says when the screen before it was not read whole; wait --new reads that.
func TestTheRecordOfAnInputSaysWhatWasNotRead(t *testing.T) {
	t.Parallel()
	record := actionRecord(nil, true, nil, nil, "tap", func() string { return "s" })
	if got := withUnread(record, &tap.Screen{}); !bytes.Equal(got, record) {
		t.Errorf("a whole screen: %s", got)
	}
	got := withUnread(record, &tap.Screen{Cut: &observe.TreeCut{Unfinished: true}})
	evidence, ok := observe.ParseActionEvidence(got)
	if !ok || evidence.Kind != "tap" || evidence.Salt != "s" || evidence.Unread != "part of the app was not read: there was no time for all of it in one look" {
		t.Errorf("%s: %+v", got, evidence)
	}
}
