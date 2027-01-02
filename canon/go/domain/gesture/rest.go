package gesture

import "math"

const (
	// A finger on glass is never quite still: when it stops, the digitizer still reports it a fraction of a point to and fro. iOS takes the
	// speed of a pan from the last touches that moved, however long ago that was. MEASURED 2027-01-02, iOS 26.5: a list and a picker wheel
	// under a finger that had rested for 1 s, and for 4 s, in one place flew on when it lifted, just as without the rest. Two moves, out
	// and back, were not enough: an app that reads both in one frame sees none (4 of 16 drags flew on). With these four no two that follow
	// each other leave the finger where it was, and 16 of 16 stayed.
	restNudges  = 4
	restNudge   = 1.0 / 3 // points: one pixel at three to the point, far inside what a long press allows
	restNudgeMS = 16
)

// Rested is a plan in which a finger that stops after it moved does so as a hand does: it goes back two thirds of a point in two steps,
// returns in two, and then stands still exactly where it was sent. A finger that lifts while it moves, or that has not moved, is left as it is.
func Rested(steps []Step) []Step {
	type finger struct {
		x, y   float64 // where it is
		dx, dy float64 // back to where it came from, a nudge long
		left   int     // nudges still to make
	}
	fingers := map[uint32]finger{}
	out := make([]Step, 0, len(steps)+4*restNudges)
	for i := 0; i < len(steps); {
		head := steps[i]
		end := min(i+1+int(head.Arg), len(steps))
		if head.Kind != TouchFrame {
			out = append(out, head)
			i++
			continue
		}
		touches := steps[i+1 : end]
		i = end
		for {
			nudged, still := false, true
			frame := make([]Step, 0, len(touches))
			for _, t := range touches {
				f := fingers[t.Arg]
				switch t.Reserved {
				case phaseMove:
					f.dx, f.dy = f.x-t.X, f.y-t.Y
					if length := math.Hypot(f.dx, f.dy); length > 0 {
						f.dx, f.dy = f.dx/length*restNudge, f.dy/length*restNudge
					}
					f.x, f.y, f.left = t.X, t.Y, restNudges
					still = false
				case phaseStay:
					if f.left > 0 {
						f.left--
						t.Reserved, nudged = phaseMove, true
						off := float64(min(f.left, restNudges-f.left)) // 1, 2, 1, 0
						t.X, t.Y = t.X+float64(off*f.dx), t.Y+float64(off*f.dy)
					}
				default:
					f = finger{x: t.X, y: t.Y}
					still = false
				}
				fingers[t.Arg] = f
				frame = append(frame, t)
			}
			rest := uint32(0)
			if nudged && still && head.Delay > restNudgeMS { // a long rest is one frame: the nudge takes the first of its time
				rest, head.Delay = head.Delay-restNudgeMS, restNudgeMS
			}
			out = append(append(out, head), frame...)
			if rest == 0 {
				break
			}
			head.Delay = rest
		}
	}
	if len(out) > MaxSteps {
		return steps
	}
	return out
}
