package suite

import (
	"context"
	"slices"
	"testing"
	"time"
)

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
	p := newPool([]string{"a", "b"})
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
	p := newPool([]string{"a", "b"})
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
	p := newPool([]string{"a", "b"})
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
