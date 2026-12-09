package suite

import (
	"context"
	"slices"
	"testing"
	"time"
)

// poolOf is a pool whose devices have all joined.
func poolOf(devices ...string) *pool {
	p := newPool()
	for _, d := range devices {
		p.join(Env{Say: func(string) {}}, d)
	}
	p.allJoined()
	return p
}

// take is the flow pool hands device within a moment, or nil when it would wait.
func take(t *testing.T, p *pool, device string) (*work, bool) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	defer context.AfterFunc(ctx, p.wake)()
	return p.next(ctx, device)
}

// ran settles w after a try on device that ended with code in secs.
func ran(p *pool, device string, w *work, pin bool, code int, secs float64) {
	w.tries = append(w.tries, Attempt{Device: device, Code: code, Seconds: secs})
	p.settle(Env{Say: func(string) {}}, device, w, pin, isInfra(code) && len(w.tries) < 2)
}

func TestPoolRetriesAFlowFirstAndOnAnotherDevice(t *testing.T) {
	p := poolOf("a", "b")
	p.queue = []*work{{i: 0}, {i: 1}, {i: 2}}
	w, _ := take(t, p, "a")
	if w == nil {
		t.Fatal("device a got no flow")
	}
	ran(p, "a", w, false, 1, 0.1)
	if got, _ := take(t, p, "a"); got == nil || got.i != 1 {
		t.Fatalf("device a got %+v, want flow 1: flow 0 ended infra on it", got)
	}
	if got, _ := take(t, p, "b"); got == nil || got.i != 0 {
		t.Fatalf("device b got %+v, want the retry of flow 0 first", got)
	}
}

func TestPoolQuarantinesOnlyOnFastFirstTriesInARow(t *testing.T) {
	p := poolOf("a", "b")
	// A pass between two fast infra first tries resets the run; second tries and slow tries do not count.
	ran(p, "a", &work{}, false, 1, 0.1)
	ran(p, "a", &work{}, false, 0, 3)
	ran(p, "a", &work{}, false, 1, 0.1)
	ran(p, "a", &work{tries: []Attempt{{Device: "b", Code: 1}}}, false, 1, 0.1)
	ran(p, "a", &work{}, false, 5, 240)
	if !slices.Equal(p.healthy, []string{"a", "b"}) {
		t.Fatalf("healthy %v", p.healthy)
	}
	ran(p, "a", &work{}, false, 21, 0.2)
	if !slices.Equal(p.healthy, []string{"b"}) {
		t.Fatalf("healthy %v, want a quarantined", p.healthy)
	}
	if got, _ := take(t, p, "a"); got != nil {
		t.Errorf("a quarantined device got %+v", got)
	}
}

func TestPoolRunsPinnedFlowsOneAtATimeOffTheDeviceTheyFailedOn(t *testing.T) {
	p := poolOf("a", "b")
	p.pins = []*work{{i: 0}, {i: 1}}
	w, pin := take(t, p, "a")
	if w == nil || w.i != 0 || !pin {
		t.Fatalf("a got %+v %v", w, pin)
	}
	ran(p, "a", w, true, 1, 0.1)
	w, pin = take(t, p, "b")
	if w == nil || w.i != 0 || !pin {
		t.Fatalf("b got %+v %v, want the retry of pin 0", w, pin)
	}
	if got, _ := take(t, p, "a"); got != nil {
		t.Fatalf("a got pin %d while pin 0 runs on b", got.i)
	}
	ran(p, "b", w, true, 0, 1)
	if got, _ := take(t, p, "a"); got == nil || got.i != 1 {
		t.Fatalf("a got %+v, want pin 1", got)
	}
}

// A device that joined first does not take back a flow that ended infra on it while another device may still join; once every up
// is done and it is still the only one, it does.
func TestPoolRetryWaitsForADeviceStillComingUp(t *testing.T) {
	p := newPool()
	p.queue = []*work{{i: 0}}
	p.join(Env{Say: func(string) {}}, "a")
	w, _ := take(t, p, "a")
	if w == nil {
		t.Fatal("a got no flow")
	}
	ran(p, "a", w, false, 1, 0.1)
	if got, _ := take(t, p, "a"); got != nil {
		t.Fatalf("a took back %+v while b may still join", got)
	}
	p.allJoined() // b's up failed
	if got, _ := take(t, p, "a"); got == nil || got.i != 0 {
		t.Fatalf("a got %+v, want the retry of flow 0 once no device will join", got)
	}
}

// REVIEW #2431 finding 2: a pinned flow that ended infra on the only device so far waits for the next one; once every up is done and
// that device is still the only one, it runs there.
func TestPoolPinRetryWaitsForADeviceStillComingUp(t *testing.T) {
	p := newPool()
	p.pins = []*work{{i: 0}}
	p.join(Env{Say: func(string) {}}, "a")
	w, pin := take(t, p, "a")
	if w == nil || !pin {
		t.Fatalf("a got %+v %v, want pin 0", w, pin)
	}
	ran(p, "a", w, true, 1, 0.1)
	if got, _ := take(t, p, "a"); got != nil {
		t.Fatalf("a took back pin %d while b may still join", got.i)
	}
	p.join(Env{Say: func(string) {}}, "b")
	if got, pin := take(t, p, "b"); got == nil || got.i != 0 || !pin {
		t.Fatalf("b got %+v %v, want the retry of pin 0", got, pin)
	}
}

func TestPoolPinRetryRunsOnTheOnlyDeviceOnceEveryUpIsDone(t *testing.T) {
	p := newPool()
	p.pins = []*work{{i: 0}}
	p.join(Env{Say: func(string) {}}, "a")
	w, _ := take(t, p, "a")
	if w == nil {
		t.Fatal("a got no pin")
	}
	ran(p, "a", w, true, 1, 0.1)
	p.allJoined() // b's up failed
	if got, pin := take(t, p, "a"); got == nil || got.i != 0 || !pin {
		t.Fatalf("a got %+v %v, want the retry of pin 0 once no device will join", got, pin)
	}
}

// The suite does not end while flows wait just because few devices have joined, and a device that joins after the last flow ended
// gets nothing.
func TestPoolLateJoinerGetsWhatIsLeft(t *testing.T) {
	p := newPool()
	p.queue = []*work{{i: 0}, {i: 1}}
	p.join(Env{Say: func(string) {}}, "a")
	w, _ := take(t, p, "a")
	if w == nil {
		t.Fatal("a got no flow")
	}
	ran(p, "a", w, false, 0, 1)
	p.join(Env{Say: func(string) {}}, "b")
	w, _ = take(t, p, "b")
	if w == nil || w.i != 1 {
		t.Fatalf("b got %+v, want flow 1", w)
	}
	ran(p, "b", w, false, 0, 1)
	p.join(Env{Say: func(string) {}}, "c")
	if got, _ := take(t, p, "c"); got != nil {
		t.Fatalf("c joined after the last flow and got %+v", got)
	}
}

// A first device on a run of fast infra tries waits for the next device rather than burn the queue, and that join quarantines it.
func TestPoolBrokenFirstDeviceWaitsForTheNextJoin(t *testing.T) {
	p := newPool()
	p.queue = []*work{{i: 0}, {i: 1}, {i: 2}}
	p.join(Env{Say: func(string) {}}, "a")
	for range quarantineAfter {
		w, _ := take(t, p, "a")
		if w == nil {
			t.Fatal("a got no flow")
		}
		ran(p, "a", w, false, 1, 0.1)
	}
	if got, _ := take(t, p, "a"); got != nil {
		t.Fatalf("a took %+v on a run of fast infra tries while b may still join", got)
	}
	p.join(Env{Say: func(string) {}}, "b")
	if !slices.Equal(p.healthy, []string{"b"}) {
		t.Fatalf("healthy %v, want a quarantined by b's join", p.healthy)
	}
}

// A held first device does not take a pinned flow either: it would spend that pin's first try on a device that fails fast.
func TestPoolHeldFirstDeviceLeavesThePinsForTheNextJoin(t *testing.T) {
	p := newPool()
	p.queue = []*work{{i: 0}, {i: 1}, {i: 2}}
	p.pins = []*work{{i: 3}}
	p.join(Env{Say: func(string) {}}, "a")
	for range quarantineAfter {
		w, _ := take(t, p, "a")
		if w == nil {
			t.Fatal("a got no flow")
		}
		ran(p, "a", w, false, 1, 0.1)
	}
	if got, pin := take(t, p, "a"); got != nil {
		t.Fatalf("a took %+v (pin %v) on a run of fast infra tries while b may still join", got, pin)
	}
}
