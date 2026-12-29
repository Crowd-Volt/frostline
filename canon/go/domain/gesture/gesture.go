// Package gesture plans the touch and keyboard input of `swipe` and `key`: the injector steps Python's planners
// (frostline_core.plan_swipe, plan_multitouch, plan_keys, key_chord, parse_key_timeline, plan_key_timeline) produce, step for
// step. Positions along an eased curve can differ in the last bits (Python's ** is libm's pow). Times are the app's: the injector schedules them on the device's clock.
package gesture

import (
	"encoding/binary"
	"fmt"
	"math"

	"frostline/domain/nextstep"
)

// Kind is an injector step kind.
type Kind uint32

// The step kinds these planners write (frostline_core.STEP_*).
const (
	Down       Kind = 1
	Move       Kind = 2
	Up         Kind = 3
	KeyDown    Kind = 5
	KeyUp      Kind = 6
	TouchFrame Kind = 7
	Finger     Kind = 8
)

// The finger phases of a touch frame.
const (
	phaseDown, phaseMove, phaseUp, phaseStay = 0, 1, 2, 3
)

const (
	// StepSize is the bytes of one encoded step.
	StepSize = 32
	// MaxSteps is the injector's plan limit.
	MaxSteps = 8192
	// keyboardPage is the HID usage page of every key step.
	keyboardPage = 0x07
	// personKey, above the page, says that a person pressed the key (runtime/arm-iohid-transport/person_keys.h).
	personKey = 0x10000
)

// Step is one injector step. Delay is how long, in app milliseconds, the injector waits after it.
type Step struct {
	X, Y     float64
	Kind     Kind
	Delay    uint32
	Arg      uint32
	Reserved uint32
}

// Encode is the plan body the injector reads (struct '<IIddII' for each step).
func Encode(steps []Step) []byte {
	out := make([]byte, 0, len(steps)*StepSize)
	for _, s := range steps {
		out = binary.LittleEndian.AppendUint32(out, uint32(s.Kind))
		out = binary.LittleEndian.AppendUint32(out, s.Delay)
		out = binary.LittleEndian.AppendUint64(out, math.Float64bits(s.X))
		out = binary.LittleEndian.AppendUint64(out, math.Float64bits(s.Y))
		out = binary.LittleEndian.AppendUint32(out, s.Arg)
		out = binary.LittleEndian.AppendUint32(out, s.Reserved)
	}
	return out
}

// Duration is how long, in app milliseconds, a plan's own delays add up to.
func Duration(steps []Step) int64 {
	var total int64
	for _, s := range steps {
		total += int64(s.Delay)
	}
	return total
}

// UsageError is a request the planner refuses. Step, when set, is the way on, and Next its command alone.
type UsageError struct {
	Message, Next string
	Step          nextstep.Step
}

// TimeHelp is the way on after a duration that cannot be read.
func TimeHelp() nextstep.Step {
	return nextstep.Frostline("help", "time").Hint("durations are app time; wall: gives host time")
}

func (e *UsageError) Error() string { return e.Message }

func usagef(format string, args ...any) error {
	return &UsageError{Message: fmt.Sprintf(format, args...)}
}

// ms turns an app time into a step delay; a plan holds at most 2^32-1 of them.
func ms(v int64) uint32 {
	return uint32(min(max(v, 0), math.MaxUint32)) //nolint:gosec // bounded here
}
