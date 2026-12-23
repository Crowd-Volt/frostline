package sampler

import (
	"testing"
	"time"
)

// A starved process sees its ticks late or not at all: they do not count against it, however long the wait is on the clock.
func TestOnlyTicksTheProcessWasThereForCount(t *testing.T) {
	start := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	for _, tc := range []struct {
		name string
		gaps []time.Duration
		want int
	}{
		{"on time", []time.Duration{5 * time.Second, 5 * time.Second, 5 * time.Second}, 3},
		{"a little late", []time.Duration{7 * time.Second, 3 * time.Second, 7500 * time.Millisecond}, 3},
		{"starved", []time.Duration{90 * time.Second, 8 * time.Second, 30 * time.Second}, 0},
		{"starved, then there again", []time.Duration{90 * time.Second, 2 * time.Second, 5 * time.Second}, 2},
	} {
		u, now := unanswered{last: start, period: 5 * time.Second}, start
		for _, gap := range tc.gaps {
			now = now.Add(gap)
			u.tick(now)
		}
		if u.ticks != tc.want {
			t.Errorf("%s: %d ticks count, want %d", tc.name, u.ticks, tc.want)
		}
	}
}
