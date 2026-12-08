package observeverbs

// RN-CORPUS-1207 cause 2 (Joplin FAB): `tap "Add new" --expect-change` answered "the screen changes: not met" while the same reply
// said effect.screen_changed: true. The expectation's activity watch was fed only after the input's settle, and the display's
// record keeps only the last update's box: when that last update is one the watch never counts (an update that marked no region,
// a caret-sized box, the status rows), the change the settle watched was lost and nothing later moved the count. The watch now
// also judges each record the settle read.

import (
	"testing"
	"time"

	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// settleRead is a record the input's settle read, ago before the input answered.
func settleRead(ago time.Duration, count uint64, box observe.Box) service.ActivitySample {
	return service.ActivitySample{Read: observe.ActivityRead{Count: count, Box: box}, Ago: ago}
}

func TestExpectChangeJudgesWhatTheSettleRead(t *testing.T) {
	t.Parallel()
	// the Joplin "Add new" button's box on a 402 x 874 display (under 2 % of the screen: a spinner's size), the menu it opens,
	// and boxes the watch never counts as a change
	fab, menu := observe.Box{318, 762, 56, 56}, observe.Box{40, 500, 340, 300}
	caret, statusRows := observe.Box{330, 790, 2, 20}, observe.Box{0, 20, 402, 40}
	for _, tc := range []struct {
		name   string
		settle []service.ActivitySample // what the input's settle read
		after  []observe.ActivityRead   // the records the check reads, one per feed (the last stays)
		met    bool
	}{
		// the brief's guess: the icon animating in place is taken for a spinner. It is not what failed: the first advance counts
		// before any loop is proven, and the check stops feeding once the change counted, so nothing takes it back.
		{name: "icon animates in place", after: []observe.ActivityRead{{Count: 3, Box: fab}, {Count: 5, Box: fab}, {Count: 7, Box: fab},
			{Count: 9, Box: fab}}, met: true},
		// the menu drew during the settle; the last update before the check is one the watch never counts
		{name: "last update marked no region", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, observe.Box{})}, after: []observe.ActivityRead{{Count: 6}}, met: true},
		{name: "last update caret-sized", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, caret)}, after: []observe.ActivityRead{{Count: 6, Box: caret}}, met: true},
		{name: "last update in the status rows", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, statusRows)}, after: []observe.ActivityRead{{Count: 6, Box: statusRows}}, met: true},
		// what the watch never counts stays uncounted when the settle read it (review of #2362: a caret blink, the status bar)
		{name: "nothing changed", after: []observe.ActivityRead{{Count: 1}}, met: false},
		{name: "a caret blinked during the settle", settle: []service.ActivitySample{settleRead(600*time.Millisecond, 2, caret),
			settleRead(100*time.Millisecond, 3, caret)}, after: []observe.ActivityRead{{Count: 4, Box: caret}}, met: false},
		{name: "only the status rows drew", settle: []service.ActivitySample{settleRead(300*time.Millisecond, 2, statusRows)},
			after: []observe.ActivityRead{{Count: 2, Box: statusRows}}, met: false},
		// a spinner turned through the settle: three updates of one small box over more than a second prove a loop, which takes
		// its earlier updates back. The reads keep the times they were read at (on main the single feed after the settle counted it).
		{name: "a spinner turned during the settle", settle: []service.ActivitySample{settleRead(1400*time.Millisecond, 2, fab),
			settleRead(900*time.Millisecond, 3, fab), settleRead(300*time.Millisecond, 4, fab)},
			after: []observe.ActivityRead{{Count: 4, Box: fab}}, met: false},
		{name: "updates that marked no region", settle: []service.ActivitySample{settleRead(300*time.Millisecond, 2, observe.Box{})},
			after: []observe.ActivityRead{{Count: 3}}, met: false},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf()}, records: []observe.ActivityRead{{Count: 1}}}
		a := newAround(o, "tap")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Change: true, Timeout: seconds(2)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		// the input and its settle happen here
		o.clock.now = o.clock.now.Add(2 * time.Second)
		o.records, o.recordAt = tc.after, 0
		found := expecting.Check(t.Context(), &service.InputDone{Activity: tc.settle})
		if met := found.Failed == nil; met != tc.met {
			t.Fatalf("%s: met %v, want %v: %s", tc.name, met, tc.met, a.stdout.String())
		}
	}
}
