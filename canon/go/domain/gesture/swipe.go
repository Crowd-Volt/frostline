package gesture

import (
	"math"
	"regexp"
	"slices"
	"strconv"
)

// A drag that rests near its start is a long press to iOS (0.5 s within 10 pt), and then nothing pans. So unless asked
// otherwise a swipe that would not have left the slop within kickMS covers KickPoints in its first KickMS (linearly), and its
// curve shapes the rest.
const (
	KickPoints = 16.0
	KickMS     = 100
	// SwipeMaxMS is the longest swipe: its 8 ms moves still fit one plan.
	SwipeMaxMS = 60_000
)

// Curve is a swipe's easing: the share of the way covered at share t of the time, both in 0..1.
type Curve func(t float64) float64

var bezierSpec = regexp.MustCompile(`^(?:cubic-bezier\()?\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*\)?$`)

func namedEases() map[string][4]float64 {
	return map[string][4]float64{"ease": {0.25, 0.1, 0.25, 1.0}, "ease-in": {0.42, 0.0, 1.0, 1.0}, "ease-out": {0.0, 0.0, 0.58, 1.0},
		"ease-in-out": {0.42, 0.0, 0.58, 1.0}}
}

// CurveNamed is the --curve shorthand's ease name.
func CurveNamed(name string) (string, bool) {
	ease, ok := map[string]string{"linear": "linear", "ease": "ease-in-out", "pan": "ease-out"}[name]
	return ease, ok
}

// Ease is a swipe's easing by name ("" and linear are constant speed) or as cubic-bezier(x1,y1,x2,y2).
func Ease(name string) (Curve, error) {
	if name == "" || name == "linear" {
		return func(t float64) float64 { return t }, nil
	}
	c, named := namedEases()[name]
	if !named {
		parts := bezierSpec.FindStringSubmatch(name)
		bad := usagef("ease: one of linear, ease, ease-in, ease-out, ease-in-out or cubic-bezier(x1,y1,x2,y2)")
		if parts == nil {
			return nil, bad
		}
		for i := range c {
			v, err := strconv.ParseFloat(parts[i+1], 64)
			if err != nil {
				return nil, bad
			}
			c[i] = v
		}
		if c[0] < 0 || c[0] > 1 || c[2] < 0 || c[2] > 1 { //nolint:gosec // c is a [4]float64
			return nil, usagef("ease: cubic-bezier x1 and x2 must be in 0..1")
		}
	}
	x1, y1, x2, y2 := c[0], c[1], c[2], c[3]
	bezier := func(a, b, u float64) float64 {
		// Each product is rounded before the sum, so the compiler cannot fuse them: the plan is the same on every machine.
		first := float64(3 * a * u * ((1 - u) * (1 - u)))
		second := float64(3 * b * u * u * (1 - u))
		return float64(first+second) + float64(u*u*u)
	}
	return func(t float64) float64 {
		lo, hi := 0.0, 1.0
		for range 40 {
			mid := (lo + hi) / 2
			if bezier(x1, x2, mid) < t {
				lo = mid
			} else {
				hi = mid
			}
		}
		return bezier(y1, y2, (lo+hi)/2)
	}, nil
}

// Swipe is one finger's swipe from X0,Y0 to X1,Y1 over MS of app time.
type Swipe struct {
	Ease           string
	X0, Y0, X1, Y1 float64
	MS             int64
	NoKick         bool
}

// progress is the swipe's share of the way over its share of the time, and whether it got the start kick.
func (s *Swipe) progress() (Curve, bool, error) {
	curve, err := Ease(s.Ease)
	if err != nil {
		return nil, false, err
	}
	distance := math.Hypot(s.X1-s.X0, s.Y1-s.Y0)
	if s.NoKick || s.MS <= 2*KickMS || distance < 2*KickPoints || curve(KickMS/float64(s.MS))*distance >= KickPoints {
		return curve, false, nil
	}
	s0, t0 := KickPoints/distance, KickMS/float64(s.MS)
	return func(t float64) float64 {
		if t <= t0 {
			return s0 * t / t0
		}
		return s0 + float64((1-s0)*curve((t-t0)/(1-t0)))
	}, true, nil
}

// Kicked reports whether the swipe gets the start kick.
func (s *Swipe) Kicked() (bool, error) {
	_, kicked, err := s.progress()
	return kicked, err
}

// Plan is the swipe's steps: moves at the digitizer's 8 ms rate, with whole delays that add up to the swipe's own time.
func (s *Swipe) Plan() ([]Step, error) {
	curve, _, err := s.progress()
	if err != nil {
		return nil, err
	}
	moves := max(4, min(int64(MaxSteps-2), s.MS/8))
	due := func(i int64) int64 { return int64(math.RoundToEven(float64(i*s.MS) / float64(moves))) }
	delay := func(i int64) uint32 { return ms(max(1, due(i+1)-due(i))) }
	out := make([]Step, 0, moves+2)
	out = append(out, Step{Kind: Down, X: s.X0, Y: s.Y0, Delay: delay(0)})
	for i := int64(1); i <= moves; i++ {
		t := curve(float64(i) / float64(moves))
		out = append(out, Step{Kind: Move, X: s.X0 + float64((s.X1-s.X0)*t), Y: s.Y0 + float64((s.Y1-s.Y0)*t), Delay: delay(i)})
	}
	return append(out, Step{Kind: Up, X: s.X1, Y: s.Y1}), nil
}

// Sample is where a finger is at TMS of a path.
type Sample struct{ TMS, X, Y float64 }

const (
	dragFrameMS = 16
	// holdFrameMS is a held finger's keep-alive frame period.
	holdFrameMS = 250
	// PathMaxMS is the longest held drag: a longer one cannot fit a plan even as keep-alive frames alone.
	PathMaxMS = MaxSteps / 2 * holdFrameMS
)

// DragPath is `swipe --hold`: down at the start, held there, moved to the end over moveMS, held there afterMS, then up.
func DragPath(x0, y0, x1, y1 float64, holdMS, moveMS, afterMS int64) []Sample {
	path := []Sample{{0, x0, y0}, {float64(holdMS), x0, y0}, {float64(holdMS + moveMS), x1, y1}}
	if afterMS != 0 {
		path = append(path, Sample{float64(holdMS + moveMS + afterMS), x1, y1})
	}
	return path
}

// PlanDrag is one finger's path as touch frames, within the injector's step limit: stationary stretches merge, and a path
// that still moves too long is resampled at a coarser frame period. width and height are the display, in points.
func PlanDrag(path []Sample, width, height float64) ([]Step, error) {
	if len(path) < 2 {
		return nil, usagef("multitouch: each finger needs >= 2 samples in time order")
	}
	for i := range len(path) - 1 {
		if path[i+1].TMS < path[i].TMS {
			return nil, usagef("multitouch: each finger needs >= 2 samples in time order")
		}
	}
	if path[len(path)-1].TMS-path[0].TMS > PathMaxMS {
		return nil, usagef("a held drag takes at most %d s of app time; split it", PathMaxMS/1000)
	}
	frame := int64(dragFrameMS)
	for range 12 {
		out := frames(path, frame, width, height)
		if len(out) <= MaxSteps {
			return out, nil
		}
		frame = int64(math.Ceil(float64(frame) * float64(len(out)) / float64(MaxSteps-16)))
	}
	return nil, usagef("multitouch: the gesture needs more than %d injector steps even at frame_ms %d; split it", MaxSteps, frame)
}

func at(path []Sample, t float64) (x, y float64) {
	for i := range len(path) - 1 {
		a, b := path[i], path[i+1]
		if a.TMS <= t && t <= b.TMS {
			u := 0.0
			if b.TMS != a.TMS {
				u = (t - a.TMS) / (b.TMS - a.TMS)
			}
			return a.X + float64((b.X-a.X)*u), a.Y + float64((b.Y-a.Y)*u)
		}
	}
	last := path[len(path)-1]
	return last.X, last.Y
}

func frames(path []Sample, frameMS int64, width, height float64) []Step {
	first, last := path[0].TMS, path[len(path)-1].TMS
	var ticks []float64
	for k := range int64((last-first)/float64(frameMS)) + 1 {
		ticks = append(ticks, first+float64(k*frameMS))
	}
	ticks = append(ticks, first, last)
	slices.Sort(ticks)
	ticks = slices.Compact(ticks)
	var out []Step
	var down, lifted bool
	var heldX, heldY, heldSince float64
	held := false
	frameAt := -1 // the index of the latest frame step kept
	for i, t := range ticks {
		if lifted {
			break
		}
		x, y := at(path, t)
		phase := uint32(phaseStay)
		switch {
		case !down:
			phase = phaseDown
		case t >= last:
			phase = phaseUp
		case x != heldX || y != heldY:
			phase = phaseMove
		}
		down, lifted, heldX, heldY = true, phase == phaseUp, x, y
		delay := int64(0)
		if i+1 < len(ticks) {
			delay = int64(math.RoundToEven(ticks[i+1] - t))
		}
		// A hold is not a stream of identical frames: stationary frames merge into the frame before, but for one keep-alive
		// frame every holdFrameMS.
		still := phase == phaseStay
		if still && len(out) != 0 && held && t-heldSince < holdFrameMS {
			out[frameAt].Delay += ms(delay)
			continue
		}
		held = still
		if still {
			heldSince = t
		}
		frameAt = len(out)
		out = append(out, Step{Kind: TouchFrame, Delay: ms(delay), Arg: 1},
			Step{Kind: Finger, X: min(max(x, 0.0), width-0.5), Y: min(max(y, 0.0), height-0.5), Reserved: phase})
	}
	return out
}
