package gesture_test

import (
	"math"
	"testing"

	"frostline/domain/gesture"
)

type touched struct {
	at    int64
	y     float64
	phase uint32
}

// played is what the app gets of one finger: when, where and in which phase.
func played(steps []gesture.Step, slot uint32) []touched {
	var out []touched
	now, next := int64(0), int64(0)
	for _, s := range steps {
		if s.Kind == gesture.TouchFrame {
			now, next = next, next+int64(s.Delay)
			continue
		}
		if s.Arg == slot {
			out = append(out, touched{at: now, y: s.Y, phase: s.Reserved})
		}
	}
	return out
}

// phases reads the planner's phase numbers off a plain tap and drag, so that the tests name them and do not guess.
func phases(t *testing.T) map[string]uint32 {
	t.Helper()
	steps, _, err := gesture.FitSamples([][]gesture.Sample{{{TMS: 0, X: 1, Y: 1}, {TMS: 16, X: 1, Y: 9}, {TMS: 32, X: 1, Y: 20}}}, 402, 874)
	got := played(steps, 0)
	if err != nil || len(got) != 3 {
		t.Fatalf("%v %v", got, err)
	}
	return map[string]uint32{"down": got[0].phase, "move": got[1].phase, "up": got[2].phase}
}

func TestARecordedFingerIsPlayedWhenItWasMade(t *testing.T) {
	// a drag as Apple's simulator gives it to an app: held for 83 ms, then sixty samples a second, the last two at one place
	ys := []float64{650, 625, 595, 563, 529, 495, 461, 428, 397, 370, 350, 350}
	path := []gesture.Sample{{TMS: 0, X: 200, Y: ys[0]}}
	for i, y := range ys[1:] {
		path = append(path, gesture.Sample{TMS: 83.33 + float64(i)*16.667, X: 200, Y: y})
	}
	steps, frame, err := gesture.FitSamples([][]gesture.Sample{path}, 402, 874)
	if err != nil || frame != 0 {
		t.Fatalf("frame %d, %v", frame, err)
	}
	moved := make([]touched, 0, len(path))
	for _, g := range played(steps, 0) {
		if n := len(moved); n == 0 || g.y != moved[n-1].y || g.phase == phases(t)["up"] {
			moved = append(moved, g)
		}
	}
	// between the hold and the first move the way is drawn, so only samples from the first move on are the recording's own
	want := path[1:]
	if len(moved) < len(want) {
		t.Fatalf("%d touches for %d samples", len(moved), len(want))
	}
	got := moved[len(moved)-len(want):]
	for i, w := range want {
		if got[i].y != w.Y || math.Abs(float64(got[i].at)-w.TMS) > 1 {
			t.Errorf("sample %d: at %d ms y %.0f, recorded at %.1f y %.0f", i, got[i].at, got[i].y, w.TMS, w.Y)
		}
	}
}

func TestAFingerWithTwoPointsMovesSixtyTimesASecondWithoutDrift(t *testing.T) {
	steps, _, err := gesture.FitSamples([][]gesture.Sample{{{TMS: 0, X: 10, Y: 100}, {TMS: 10000, X: 10, Y: 700}}}, 402, 874)
	got := played(steps, 0)
	if err != nil || len(got) != 601 || got[600].at != 10000 {
		t.Fatalf("%d touches, last at %d ms, %v", len(got), got[len(got)-1].at, err)
	}
	for i, g := range got {
		if math.Abs(float64(g.at)-float64(i)*1000/60) > 0.51 {
			t.Fatalf("touch %d is at %d ms", i, g.at)
		}
	}
}

func TestAFingerThatLiftsWhereItLastMovedMovesFirst(t *testing.T) {
	ph := phases(t)
	steps, _, err := gesture.FitSamples([][]gesture.Sample{{{TMS: 0, X: 10, Y: 100}, {TMS: 16, X: 10, Y: 120}, {TMS: 33, X: 10, Y: 150}, {TMS: 33, X: 10, Y: 150}}}, 402, 874)
	got := played(steps, 0)
	if err != nil || len(got) != 4 || got[2].phase != ph["move"] || got[2].y != 150 || got[3].phase != ph["up"] || got[2].at != 33 || got[3].at != 33 {
		t.Fatalf("%+v %v", got, err)
	}
}

func TestTwoFingersKeepTheirOwnEnds(t *testing.T) {
	ph := phases(t)
	a := []gesture.Sample{{TMS: 0, X: 10, Y: 100}, {TMS: 100, X: 10, Y: 200}}
	b := []gesture.Sample{{TMS: 41, X: 90, Y: 300}, {TMS: 102, X: 90, Y: 400}}
	steps, _, err := gesture.FitSamples([][]gesture.Sample{a, b}, 402, 874)
	if err != nil {
		t.Fatal(err)
	}
	for slot, want := range map[uint32][2]int64{0: {0, 100}, 1: {41, 102}} {
		got := played(steps, slot)
		if len(got) == 0 {
			t.Fatalf("finger %d never comes down", slot)
		}
		if got[0].at != want[0] || got[0].phase != ph["down"] || got[len(got)-1].at != want[1] || got[len(got)-1].phase != ph["up"] {
			t.Errorf("finger %d: %+v", slot, got)
		}
		ups := 0
		for _, g := range got {
			if g.phase == ph["up"] {
				ups++
			}
		}
		if ups != 1 {
			t.Errorf("finger %d lifts %d times", slot, ups)
		}
	}
}

func TestSamplesCloserThanAPhoneTakesThemAreLeftOut(t *testing.T) {
	var path []gesture.Sample
	for i := range 201 {
		path = append(path, gesture.Sample{TMS: float64(i), X: 10, Y: 100 + float64(i)})
	}
	steps, frame, err := gesture.FitSamples([][]gesture.Sample{path}, 402, 874)
	got := played(steps, 0)
	if err != nil || frame != 0 || len(got) != 51 || got[50].at != 200 || got[50].y != 300 {
		t.Fatalf("%d touches, frame %d, %v", len(got), frame, err)
	}
}

func TestAGestureTooLongForItsOwnSamplesFallsBackToAGrid(t *testing.T) {
	steps, frame, err := gesture.FitSamples([][]gesture.Sample{{{TMS: 0, X: 100, Y: 100}, {TMS: 200000, X: 300, Y: 700}}}, 402, 874)
	if err != nil || frame != 49 || len(steps) > gesture.MaxSteps {
		t.Fatalf("%d steps, frame %d, %v", len(steps), frame, err)
	}
}

func TestAGestureHasALongestTime(t *testing.T) {
	t.Parallel()
	plans := map[string]func([][]gesture.Sample) ([]gesture.Step, error){
		"samples": func(p [][]gesture.Sample) ([]gesture.Step, error) {
			steps, _, err := gesture.FitSamples(p, 402, 874)
			return steps, err
		},
		"grid": func(p [][]gesture.Sample) ([]gesture.Step, error) {
			steps, _, err := gesture.FitFingers(p, gesture.DefaultFrameMS, 402, 874)
			return steps, err
		},
		"xctest": func(p [][]gesture.Sample) ([]gesture.Step, error) { return gesture.PlanXCTest(p, 402, 874) },
	}
	hold := func(ms float64) [][]gesture.Sample {
		return [][]gesture.Sample{{{TMS: 0, X: 100, Y: 100}, {TMS: ms, X: 100, Y: 100}}}
	}
	for name, plan := range plans {
		if steps, err := plan(hold(1e12)); err == nil || steps != nil {
			t.Errorf("%s: a press of 1e12 ms is planned: %d steps", name, len(steps))
		}
		late := [][]gesture.Sample{{{TMS: 0, X: 1, Y: 1}, {TMS: 50, X: 1, Y: 1}}, {{TMS: 1e12, X: 2, Y: 2}, {TMS: 1e12 + 50, X: 2, Y: 2}}}
		if steps, err := plan(late); err == nil || steps != nil {
			t.Errorf("%s: a second finger after 1e12 ms is planned: %d steps", name, len(steps))
		}
	}
	for _, name := range []string{"samples", "grid"} {
		steps, err := plans[name](hold(60_000))
		if err != nil || gesture.Duration(steps) != 60_000 {
			t.Errorf("%s: a press of a minute lasts %d ms (%v)", name, gesture.Duration(steps), err)
		}
	}
}
