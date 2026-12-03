package gesture

import "math"

// The paths of the named multi-finger gestures, `gesture rotate` and `swipe --fingers N`: both are multitouch plans.

const (
	// handRestMS is how long the fingers of a rotation rest before they turn and before they lift: UIKit's two-finger
	// recognizers want both touches down first (as `gesture pinch` does).
	handRestMS = 30
	// FingerSpacing is the distance, in points, between neighbouring fingers of a multi-finger swipe.
	FingerSpacing = 50
	// maxMoves bounds the samples of one named gesture's path.
	maxMoves = 4000
	// swipeFrameMS is the digitizer's period, the single-finger swipe's.
	swipeFrameMS = 8
)

// RotatePaths is two fingers opposite each other, distance apart around (cx, cy), turning by degrees over ms of app time.
// They start level (one left, one right of the centre); positive degrees turn clockwise on screen.
func RotatePaths(cx, cy, degrees, distance float64, ms int64) [][]Sample {
	moves := max(4, min(ms/DefaultFrameMS, maxMoves), min(int64(math.Ceil(math.Abs(degrees)/5)), maxMoves))
	paths := make([][]Sample, 2)
	for finger := range paths {
		radius := distance / 2
		if finger == 0 {
			radius = -radius
		}
		point := func(at float64, k int64) Sample {
			angle := degrees * math.Pi / 180 * float64(k) / float64(moves)
			return Sample{TMS: at, X: cx + radius*math.Cos(angle), Y: cy + radius*math.Sin(angle)}
		}
		path := []Sample{point(0, 0)}
		for k := range moves + 1 {
			path = append(path, point(handRestMS+float64(ms*k)/float64(moves), k))
		}
		paths[finger] = append(path, point(float64(ms+2*handRestMS), moves))
	}
	return paths
}

// Paths is the swipe made by several fingers side by side: each finger follows the swipe's own curve (and start kick),
// FingerSpacing apart across the direction of travel, centred on the swipe's line. All go down and lift together.
func (s *Swipe) Paths(fingers int) ([][]Sample, error) {
	curve, _, err := s.progress()
	if err != nil {
		return nil, err
	}
	dx, dy := s.X1-s.X0, s.Y1-s.Y0
	// across is the unit normal of the travel, pointing right (or down) whichever way the swipe goes.
	acrossX, acrossY := 1.0, 0.0
	if length := math.Hypot(dx, dy); length > 0 {
		acrossX, acrossY = math.Abs(dy)/length, math.Abs(dx)/length
		if dx*dy > 0 {
			acrossY = -acrossY
		}
	}
	moves := max(4, min(s.MS/swipeFrameMS, maxMoves))
	paths := make([][]Sample, fingers)
	for finger := range paths {
		off := (float64(finger) - float64(fingers-1)/2) * FingerSpacing
		path := make([]Sample, 0, moves+1)
		for i := range moves + 1 {
			share := float64(i) / float64(moves)
			way := curve(share)
			path = append(path, Sample{TMS: float64(s.MS) * share, X: s.X0 + dx*way + acrossX*off, Y: s.Y0 + dy*way + acrossY*off})
		}
		paths[finger] = path
	}
	return paths, nil
}

// FitPaths is the paths of a named gesture as an injector plan on a width by height display, a frame every digitizer period
// where the plan has room for it.
func FitPaths(paths [][]Sample, width, height float64) ([]Step, error) {
	steps, _, err := FitFingers(paths, swipeFrameMS, width, height)
	return steps, err
}
