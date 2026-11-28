package gesture

import (
	"math"
	"regexp"
	"strconv"
)

// Time is one parsed duration as a reply's `time` block reports it.
type Time struct {
	Given  string  `json:"given"`
	AppMS  float64 `json:"app_ms"`
	WallMS float64 `json:"wall_ms"`
}

var durationSpec = regexp.MustCompile(`^\s*(?:(app|wall)\s*:\s*)?(\d+(?:\.\d+)?)\s*(ms|s)?\s*$`)

// ParseTime reads '800', '800ms', '1.5s', 'app:4s' or 'wall:64s' on a device at time scale. A bare number is in unit
// ("ms" or "s"). Times are the app's: a wall time is divided by the scale.
func ParseTime(value, what, unit string, scale int64) (Time, error) {
	parts := durationSpec.FindStringSubmatch(value)
	if parts == nil {
		spelled := "seconds"
		if unit == "ms" {
			spelled = "ms"
		}
		return Time{}, &UsageError{Message: what + " " + pyRepr(value) + ": use a number of " + spelled +
			", 800ms, 1.5s, app:4s or wall:64s", Next: "frostline help time   (durations are app time; wall: gives host time)"}
	}
	if parts[3] != "" {
		unit = parts[3]
	}
	number, err := strconv.ParseFloat(parts[2], 64)
	if err != nil || math.IsInf(number, 0) {
		return Time{}, usagef("%s %s: the number is too large", what, pyRepr(value))
	}
	if unit == "s" {
		number *= 1000
	}
	scale = max(1, scale)
	if parts[1] == "wall" {
		number /= float64(scale)
	}
	round := func(f float64) float64 { return math.RoundToEven(f*1000) / 1000 }
	return Time{Given: value, AppMS: round(number), WallMS: round(number * float64(scale))}, nil
}

// maxTimeMS bounds a duration that has no limit of its own, so its milliseconds stay a plan's delay.
const maxTimeMS = 3_600_000

// Millis is the duration as whole app milliseconds (Python rounds halves to even), within an hour.
func (t Time) Millis(what string) (int64, error) {
	if t.AppMS > maxTimeMS {
		return 0, usagef("%s must be at most %d s of app time; %s is longer", what, maxTimeMS/1000, pyRepr(t.Given))
	}
	return int64(math.RoundToEven(t.AppMS)), nil
}
