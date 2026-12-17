package fls1

import (
	"bytes"
	"errors"
	"testing"
)

// SEC-3257 N1: the decoder is the boundary for animation values the viewer divides by or solves over. SEC-3246 F4: every rule
// has a twin in the guest's reader (stq_anim1), so what the guest sends is never refused: damping 0 and list counts that do
// not fit the values are accepted and round-trip exactly.
func TestAnimationValuesTheViewerCannotEvaluateAreRefused(t *testing.T) {
	t.Parallel()
	spring := func(m, k, c float32) Animation {
		return anim(Spring{Basic: Basic{To: AFloat(1)}, Mass: m, Stiffness: k, Damping: c})
	}
	cubic := func(x1, x2 float32) Animation {
		return anim(Basic{To: AFloat(1), Timing: Timing{Cubic: true, C: [4]float32{x1, 0, x2, 1}}})
	}
	keyframe := func(values int, times []float32, timings int) Animation {
		k := Keyframe{KeyTimes: times}
		for range values {
			k.Values = append(k.Values, AFloat(1))
		}
		for range timings {
			k.Timings = append(k.Timings, Timing{})
		}
		return anim(k)
	}
	for _, c := range []struct {
		name string
		a    Animation
		ok   bool
	}{
		{"spring", spring(1, 100, 10), true},
		{"spring mass 0", spring(0, 100, 10), false},
		{"spring stiffness subnormal", spring(1, 1e-40, 10), false},
		{"spring damping negative", spring(1, 100, -1), false},
		{"spring damping 0", spring(1, 100, 0), true},
		{"spring damping subnormal", spring(1, 100, 1e-40), false},
		{"cubic", cubic(0.42, 0.58), true},
		{"cubic x1 below 0", cubic(-0.1, 0.58), false},
		{"cubic x2 over 1", cubic(0.42, 1.5), false},
		{"cubic y may overshoot", anim(Basic{To: AFloat(1), Timing: Timing{Cubic: true, C: [4]float32{0.3, -0.5, 0.7, 1.6}}}), true},
		{"keyframes", keyframe(3, []float32{0, 0.5, 1}, 2), true},
		{"keyframes without times or timings", keyframe(3, nil, 0), true},
		{"keyframes one timing for all", keyframe(3, nil, 1), true},
		{"key time over 1", keyframe(2, []float32{0, 1.5}, 0), false},
		{"key time below 0", keyframe(2, []float32{-0.1, 1}, 0), false},
		{"key times decrease", keyframe(3, []float32{0, 0.7, 0.4}, 0), false},
		{"key times count", keyframe(3, []float32{0, 1}, 0), true},
		{"timings count", keyframe(3, nil, 3), true},
		// stq_anim1's bounds: stiffness/mass in [1e-6, 1e8]; 1 to 64 values, at most 64 key times and timings
		{"spring ratio 1e8", spring(1, 1e8, 0), true},
		{"spring ratio over 1e8", spring(1e-3, 1e6, 0), false},
		{"spring ratio under 1e-6", spring(1e6, 0.5, 0), false},
		{"64 keyframes, times and timings", keyframe(64, make([]float32, 64), 64), true},
		{"no keyframe values", keyframe(0, nil, 0), false},
		{"65 keyframes", keyframe(65, nil, 0), false},
		{"65 key times", keyframe(3, make([]float32, 65), 0), false},
		{"65 timings", keyframe(3, nil, 65), false},
	} {
		b, err := AppendMessage(nil, Commit{Seq: 1, Ops: []Op{AnimOp{ID: 1, Key: "opacity", Anim: c.a}}})
		if err != nil {
			t.Fatalf("%s: encode: %v", c.name, err)
		}
		m, err := Decode(b, &DefaultLimits)
		if c.ok && err != nil {
			t.Errorf("%s: refused: %v", c.name, err)
		}
		if c.ok && err == nil {
			again, encErr := AppendMessage(nil, m)
			if encErr != nil || !bytes.Equal(again, b) {
				t.Errorf("%s: does not round-trip exactly: %v", c.name, encErr)
			}
		}
		if !c.ok && !errors.Is(err, ErrShape) {
			t.Errorf("%s: want ErrShape, got %v", c.name, err)
		}
	}
}
