package tap

import (
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/settle"
)

// An activity record keeps its last damage box while nothing new is drawn, so only a count that advanced says that the box
// moved now.
func TestRecentMotionCountsActivityOnlyWhenItAdvances(t *testing.T) {
	box := model.Rect{X: 0, Y: 300, Width: 402, Height: 200, Space: model.SpaceDisplay}
	baseline := domaintest.Observed(10, model.Activity{Count: 7, Damage: &box})
	motion, err := newRecentMotion(&Call{Baseline: baseline, Snapshot: domaintest.Snapshot()})
	if err != nil {
		t.Fatal(err)
	}
	sample := func(at model.MonotonicNS, count int64) {
		seen := domaintest.Observed(at, model.Activity{Count: count, Damage: &box})
		motion.add(*seen, seen)
	}
	sample(20, 7)
	if got := motion.region(); got != nil {
		t.Fatalf("a box that did not move now: %+v", got)
	}
	sample(30, 8)
	if got := motion.region(); got == nil || *got != box {
		t.Fatalf("an advanced count: %+v", got)
	}
	// A sample the settle refused is not evidence: the newest accepted one is still an earlier one.
	refused := domaintest.Observed(40, domaintest.Moved(model.Rect{Y: 800, Width: 10, Height: 10, Space: model.SpaceDisplay}))
	motion.add(*refused, baseline)
	if got := motion.region(); got == nil || *got != box {
		t.Fatalf("a refused sample moved the region: %+v", got)
	}
	// Two boxes within the window join into the rectangle around both.
	other := domaintest.Observed(50, domaintest.Moved(model.Rect{X: 100, Y: 600, Width: 50, Height: 20, Space: model.SpaceDisplay}))
	motion.add(*other, other)
	want := model.Rect{X: 0, Y: 300, Width: 402, Height: 320, Space: model.SpaceDisplay}
	if got := motion.region(); got == nil || *got != want {
		t.Fatalf("union: %+v", got)
	}
}

// At time scale 8 the one-second window lasts eight host seconds, and it ends at the last sample the settle accepted:
// not at the last moving one, and not at a sample it refused.
func TestTheMotionWindowEndsAtTheLastAcceptedSample(t *testing.T) {
	const second = model.MonotonicNS(1e9)
	snapshot := domaintest.Snapshot() // time scale 8
	windows, err := settle.WindowsFromApp(snapshot, 67, 250, 700)
	if err != nil {
		t.Fatal(err)
	}
	receipt := domaintest.Receipt()
	deadline := 20 * second
	early := model.Rect{X: 0, Y: 100, Width: 402, Height: 100, Space: model.SpaceDisplay}
	late := model.Rect{X: 0, Y: 600, Width: 402, Height: 100, Space: model.SpaceDisplay}
	type step struct {
		seen model.Observation // nil: nothing could be read
		at   model.MonotonicNS
	}
	run := func(steps []step) (settle.Phase, *model.Rect) {
		t.Helper()
		motion, err := newRecentMotion(&Call{Snapshot: snapshot})
		if err != nil {
			t.Fatal(err)
		}
		var state settle.State = settle.NewSampling(receipt, model.Budget{Deadline: deadline}, windows,
			domaintest.Geometry(), model.ExpectNothing)
		for i, next := range steps {
			waiting, ok := state.(*settle.SamplingState)
			if !ok {
				t.Fatalf("sample %d: the wait ended early in %v", i, state.Phase())
			}
			event := settle.Sample{At: next.at, Observation: next.seen}
			after, _, err := settle.Advance(waiting, event)
			if err != nil {
				t.Fatal(err)
			}
			motion.add(next.seen, settle.LastAccepted(waiting, event))
			state = after
		}
		return state.Phase(), motion.region()
	}
	moved := func(at model.MonotonicNS, box model.Rect) step {
		return step{*domaintest.Observed(at, domaintest.Moved(box)), at}
	}
	still := func(stamp, at model.MonotonicNS) step { return step{*domaintest.Observed(stamp), at} }

	// Moving at the deadline, and the last sample is still. The early box is 7.5 s before the last movement and 8.5 s before
	// the last accepted sample, so it is out of the window.
	phase, got := run([]step{moved(deadline-8500*second/1000, early), moved(deadline-second, late), still(deadline, deadline)})
	if phase != settle.MovingAtDeadline || got == nil || *got != late {
		t.Fatalf("moving at the deadline: %v, %+v", phase, got)
	}
	// Evidence runs out. An unreadable sample undoes the quiet time, and the last accepted sample is ten seconds after the
	// early box. The final sample is refused (an old stamp): it must not pull the window back over that box.
	phase, got = run([]step{moved(second, early), moved(10*second, late), still(11*second, 11*second),
		{nil, 12 * second}, still(2*second, deadline)})
	if phase != settle.EvidenceUnavailable || got == nil || *got != late {
		t.Fatalf("evidence unavailable: %v, %+v", phase, got)
	}
}
