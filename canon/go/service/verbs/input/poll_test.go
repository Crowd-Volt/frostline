package inputverbs

import (
	"context"
	"testing"
	"time"

	"frostline/ports"
)

// presenter is an observer whose display presents once, after a delay, and says nothing else.
type presenter struct {
	ports.Observer
	known   bool
	present time.Duration
}

func (p presenter) Activity(context.Context) (uint64, bool) { return 7, p.known }

func (p presenter) AwaitPresent(ctx context.Context, _ uint64, wait time.Duration) error {
	_ = sleepFor(ctx, min(p.present, wait))
	return nil
}

func sleepFor(ctx context.Context, d time.Duration) error { hold(ctx, d); return ctx.Err() }

// A poll that has a display ends when the display presents, not after the whole period; one without a display record waits the
// period out, as a test's virtual time does.
func TestAPollEndsWhenTheDisplayPresents(t *testing.T) {
	v := &Verbs{presents: true, pause: hold}
	began := time.Now()
	v.poll(t.Context(), presenter{known: true, present: 60 * time.Millisecond}, 2*time.Second)
	if took := time.Since(began); took < 55*time.Millisecond || took > time.Second {
		t.Fatalf("a poll of 2 s on a display that presented at 60 ms took %v", took)
	}
}

func TestAPollWaitsTheFloorWhenTheDisplayPresentsAtOnce(t *testing.T) {
	v := &Verbs{presents: true, pause: hold}
	began := time.Now()
	v.poll(t.Context(), presenter{known: true}, 2*time.Second)
	if took := time.Since(began); took < pollFloor-time.Millisecond || took > time.Second {
		t.Fatalf("a display that presents every frame ended the poll after %v, floor %v", took, pollFloor)
	}
}

func TestAPollWithNoDisplayRecordPausesThePeriod(t *testing.T) {
	var paused time.Duration
	v := &Verbs{presents: true, pause: func(_ context.Context, d time.Duration) { paused += d }}
	v.poll(t.Context(), presenter{known: false}, 250*time.Millisecond)
	if paused != 250*time.Millisecond {
		t.Fatalf("paused %v", paused)
	}
	paused = 0
	(&Verbs{pause: v.pause}).poll(t.Context(), presenter{known: true}, 100*time.Millisecond) // virtual time: no presents
	if paused != 100*time.Millisecond {
		t.Fatalf("virtual time paused %v", paused)
	}
}

func (presenter) Scene(context.Context) ports.SceneHold { return ports.SceneShown }
