package gesture_test

import (
	"math"
	"testing"

	"frostline/domain/gesture"
)

// touch is one finger's part of a frame, and when it is.
type touch struct {
	at    int64
	x, y  float64
	phase uint32
}

func touches(steps []gesture.Step, slot uint32) []touch {
	out, now := []touch{}, int64(0)
	for i := 0; i < len(steps); i += 1 + int(steps[i].Arg) {
		for _, f := range steps[i+1 : i+1+int(steps[i].Arg)] {
			if f.Arg == slot {
				out = append(out, touch{now, f.X, f.Y, f.Reserved})
			}
		}
		now += int64(steps[i].Delay)
	}
	return out
}

func TestAFingerThatStopsIsSeenToStop(t *testing.T) {
	plan, err := gesture.PlanDrag(gesture.DragPath(200, 600, 200, 440, 50, 300, 1000), 402, 874)
	if err != nil {
		t.Fatal(err)
	}
	got := gesture.Rested(plan)
	if gesture.Duration(got) != gesture.Duration(plan) {
		t.Errorf("it takes %d ms, and took %d", gesture.Duration(got), gesture.Duration(plan))
	}
	var rest []touch
	for _, at := range touches(got, 0) {
		if at.at > 352 {
			rest = append(rest, at)
		}
	}
	if len(rest) < 6 {
		t.Fatalf("the rest is %+v", rest)
	}
	for i, thirds := range []float64{1, 2, 1, 0} {
		if at := rest[i]; at.phase != 1 || math.Abs(at.y-440-thirds/3) > 1e-9 || at.at != rest[0].at+int64(16*i) {
			t.Errorf("nudge %d is %+v, %g thirds of a point back were due", i, at, thirds)
		}
	}
	if rest[3].y != 440 || rest[4].phase != 3 {
		t.Errorf("after the nudges it is at %+v, then %+v", rest[3], rest[4])
	}
	if last := rest[len(rest)-1]; last.phase != 2 || last.x != 200 || last.y != 440 {
		t.Errorf("it lifts at %+v", last)
	}
}

func TestAFingerThatDoesNotStopIsLeftAlone(t *testing.T) {
	for name, path := range map[string][]gesture.Sample{
		"lifts while it moves": gesture.DragPath(200, 600, 200, 440, 50, 300, 0),
		"never moved":          {{TMS: 0, X: 100, Y: 100}, {TMS: 900, X: 100, Y: 100}},
	} {
		plan, err := gesture.PlanDrag(path, 402, 874)
		if err != nil {
			t.Fatal(err)
		}
		got := gesture.Rested(plan)
		if len(got) != len(plan) {
			t.Fatalf("%s: %d steps, were %d", name, len(got), len(plan))
		}
		for i := range got {
			if got[i] != plan[i] {
				t.Errorf("%s: step %d is %+v, was %+v", name, i, got[i], plan[i])
			}
		}
	}
}

// One finger rests while the other goes on: only the one that rests is nudged, and the frames and their times stay.
func TestOneOfTwoFingersStops(t *testing.T) {
	plan, _, err := gesture.FitFingers([][]gesture.Sample{
		{{TMS: 0, X: 100, Y: 400}, {TMS: 200, X: 150, Y: 400}, {TMS: 600, X: 150, Y: 400}},
		{{TMS: 0, X: 300, Y: 400}, {TMS: 600, X: 200, Y: 400}},
	}, 16, 402, 874)
	if err != nil {
		t.Fatal(err)
	}
	got := gesture.Rested(plan)
	if gesture.Frames(got) != gesture.Frames(plan) || gesture.Duration(got) != gesture.Duration(plan) {
		t.Errorf("%d frames in %d ms, were %d in %d", gesture.Frames(got), gesture.Duration(got), gesture.Frames(plan), gesture.Duration(plan))
	}
	nudged := 0
	for _, at := range touches(got, 0) {
		if at.x != 150 && at.at > 210 {
			nudged++
		}
	}
	if nudged != 3 {
		t.Errorf("the resting finger is off its place %d times", nudged)
	}
	before, after := touches(plan, 1), touches(got, 1)
	if len(before) == 0 || len(before) != len(after) {
		t.Fatalf("the moving finger has %d touches, had %d", len(after), len(before))
	}
	for i := range before {
		if before[i] != after[i] {
			t.Errorf("the moving finger is at %+v, was at %+v", after[i], before[i])
		}
	}
}

func TestATapIsNoRest(t *testing.T) {
	plan := gesture.Taps([]uint32{4}, 40, 40)
	if got := gesture.Rested(plan); len(got) != len(plan) {
		t.Errorf("%d steps, were %d", len(got), len(plan))
	}
}
