package lifecycleverbs

import (
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// The copy starts prefsMargin after the next device-clock multiple of 10 s: cfprefsd's write tick.
func TestForkWaitsForTheNextPreferencesTick(t *testing.T) {
	s := model.MonotonicNS(time.Second)
	for _, tc := range []struct {
		now   model.MonotonicNS
		clock ports.DeviceClock
		want  time.Duration
	}{
		{now: 103 * s, clock: ports.HostClock(), want: 7*time.Second + prefsMargin},
		{now: 110 * s, clock: ports.HostClock(), want: 10*time.Second + prefsMargin},      // on a boundary: the next one
		{now: 119*s + s/2, clock: ports.DeviceClock{}, want: time.Second/2 + prefsMargin}, // unknown mapping: the host's own clock
		// a device at half speed (2 host ns per device ns), device time 40 s at host 100 s: the boundary 50 s is host 120 s
		{now: 100 * s, clock: ports.SegmentClock(2, 100*s, 40*s), want: 20*time.Second + prefsMargin},
	} {
		if got := untilTick(tc.now, tc.clock); got != tc.want {
			t.Errorf("untilTick(%d, %+v) = %s, want %s", tc.now, tc.clock, got, tc.want)
		}
	}
}

func TestTheStatusBarClockIsNoLandingEvidence(t *testing.T) {
	for label, want := range map[string]bool{"10:19": true, "10:19 PM": true, "9:05 AM": true, "Home": false, "1:2": false, "Page 1 of 3": false} {
		if got := clockLabel(label); got != want {
			t.Errorf("clockLabel(%q) = %v, want %v", label, got, want)
		}
	}
}

func TestForkReadsTheAddedAppFromTheRecord(t *testing.T) {
	for _, tc := range []struct {
		doc         map[string]any
		app, bundle string
	}{
		{map[string]any{"app": map[string]any{"name": "wikipedia", "bundle_id": "org.wikimedia.wikipedia"}}, "wikipedia", "org.wikimedia.wikipedia"},
		{map[string]any{"app": map[string]any{"source": "/var/lib/frostline/apps/bark.app", "bundle_id": "me.fin.bark"}}, "bark", "me.fin.bark"},
		{map[string]any{}, "", ""},
	} {
		if app, bundle := forkApp(tc.doc); app != tc.app || bundle != tc.bundle {
			t.Errorf("forkApp(%v) = %q %q, want %q %q", tc.doc, app, bundle, tc.app, tc.bundle)
		}
	}
}
