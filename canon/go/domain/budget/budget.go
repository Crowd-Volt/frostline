// Package budget converts app durations once and bounds them by the host deadline.
package budget

import (
	"math"

	"frostline/domain/model"
)

// WallDuration converts an app duration to host time at the session's time scale.
func WallDuration(d model.AppMilliseconds, scale model.TimeScale) (model.HostDurationNS, error) {
	if !scale.Valid() {
		return 0, &model.InvalidValue{Field: "app duration and scale"}
	}
	// At most (2^32-1) * 1000 * 1e6 < 2^63, so this cannot overflow.
	return model.HostDurationNS(int64(d) * int64(scale) * 1_000_000), nil
}

// Bound narrows b to now plus d converted against the snapshot. A nested request never extends its parent's deadline.
func Bound(b model.Budget, now model.MonotonicNS, d model.AppMilliseconds, snapshot *model.Snapshot) (model.Budget,
	error) {
	if now < 0 {
		return model.Budget{}, &model.InvalidValue{Field: "monotonic instant"}
	}
	wall, err := WallDuration(d, snapshot.TimeScale)
	if err != nil {
		return model.Budget{}, err
	}
	return model.Budget{Deadline: min(b.Deadline, Add(now, wall))}, nil
}

// Exhausted reports whether now has reached the deadline.
func Exhausted(b model.Budget, now model.MonotonicNS) bool { return now >= b.Deadline }

// Add returns at plus d, saturating at the largest instant instead of wrapping.
func Add(at model.MonotonicNS, d model.HostDurationNS) model.MonotonicNS {
	if d > 0 && int64(at) > math.MaxInt64-int64(d) {
		return math.MaxInt64
	}
	return at + model.MonotonicNS(d)
}
