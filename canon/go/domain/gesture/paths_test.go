package gesture

import (
	"math"
	"testing"
)

func near(a, b float64) bool { return math.Abs(a-b) < 1e-6 }

func TestRotatePathsTurnOppositeFingersByTheAngle(t *testing.T) {
	for _, degrees := range []float64{90, -45, 360} {
		paths := RotatePaths(200, 400, degrees, 100, 600)
		for i, want := range []Sample{{X: 150, Y: 400}, {X: 250, Y: 400}} {
			first, last := paths[i][0], paths[i][len(paths[i])-1]
			if !near(first.X, want.X) || !near(first.Y, want.Y) || first.TMS != 0 || last.TMS != 660 {
				t.Fatalf("%g finger %d starts %+v, ends at %g", degrees, i, first, last.TMS)
			}
			turn := degrees * math.Pi / 180
			dx, dy := want.X-200, want.Y-400
			if x, y := 200+dx*math.Cos(turn)-dy*math.Sin(turn), 400+dx*math.Sin(turn)+dy*math.Cos(turn); !near(last.X, x) || !near(last.Y, y) {
				t.Fatalf("%g finger %d ends %+v, want %g,%g", degrees, i, last, x, y)
			}
		}
	}
	// y grows downward, so a positive angle takes the right-hand finger down: clockwise.
	if quarter := RotatePaths(200, 400, 90, 100, 600)[1]; quarter[len(quarter)/2].Y <= 400 {
		t.Fatal("90 degrees did not turn clockwise")
	}
}

func TestSwipeFingersGoSideBySideAcrossTheTravel(t *testing.T) {
	for _, c := range []struct {
		s       Swipe
		fingers int
		dx, dy  float64 // from one finger to the next
	}{
		{Swipe{X0: 200, Y0: 600, X1: 200, Y1: 300, MS: 300}, 3, 50, 0},
		{Swipe{X0: 200, Y0: 300, X1: 200, Y1: 600, MS: 300}, 2, 50, 0},
		{Swipe{X0: 100, Y0: 400, X1: 300, Y1: 400, MS: 300}, 2, 0, 50},
		{Swipe{X0: 200, Y0: 400, X1: 200, Y1: 400, MS: 300}, 2, 50, 0},
	} {
		paths, err := c.s.Paths(c.fingers)
		if err != nil || len(paths) != c.fingers {
			t.Fatalf("%+v: %d paths, %v", c.s, len(paths), err)
		}
		mid := float64(c.fingers-1) / 2
		for i, path := range paths {
			first, last := path[0], path[len(path)-1]
			offX, offY := (float64(i)-mid)*c.dx, (float64(i)-mid)*c.dy
			if !near(first.X, c.s.X0+offX) || !near(first.Y, c.s.Y0+offY) || !near(last.X, c.s.X1+offX) || !near(last.Y, c.s.Y1+offY) ||
				first.TMS != 0 || last.TMS != 300 {
				t.Fatalf("%+v finger %d: %+v to %+v", c.s, i, first, last)
			}
		}
		steps, err := FitPaths(paths, 402, 874)
		if err != nil || steps[0].Kind != TouchFrame || steps[0].Arg != uint32(c.fingers) || len(steps) > MaxSteps { //nolint:gosec // 2 or 3
			t.Fatalf("%+v: %v, first %+v", c.s, err, steps[0])
		}
	}
}

func TestTheLongestMultiFingerSwipeStillFitsAPlan(t *testing.T) {
	s := Swipe{X0: 200, Y0: 800, X1: 200, Y1: 100, MS: SwipeMaxMS}
	paths, err := s.Paths(3)
	if err != nil {
		t.Fatal(err)
	}
	if steps, err := FitPaths(paths, 402, 874); err != nil || len(steps) > MaxSteps {
		t.Fatalf("%d steps, %v", len(steps), err)
	}
}
