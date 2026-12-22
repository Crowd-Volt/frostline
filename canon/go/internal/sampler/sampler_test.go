package sampler_test

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"frostline/internal/sampler"
)

func TestUntilNeedsAReason(t *testing.T) {
	err := sampler.Until(t.Context(), sampler.Reason{}, time.Millisecond, func(context.Context) (bool, error) { return true, nil })
	if !errors.Is(err, sampler.ErrNoReason) {
		t.Fatalf("a sampled condition with no reason: %v", err)
	}
}

func TestEveryReasonSaysWhy(t *testing.T) {
	for _, r := range []sampler.Reason{sampler.PixelStill, sampler.ValueStill, sampler.CPURate, sampler.ForeignServer,
		sampler.AXTree, sampler.Descendants, sampler.NoDisplay, sampler.ForeignFile, sampler.CostSample, sampler.RevokeCheck, sampler.Keepalive,
		sampler.WriteBehind, sampler.Watchdog, sampler.Stalled, sampler.Retry, sampler.NoInotify, sampler.BootThreads, sampler.Progress, sampler.GuestRing} {
		if r.String() == "" || len(r.Why()) < 20 {
			t.Errorf("reason %q has no written why", r)
		}
	}
}

func TestUntilProbesAtOnceAndThenEveryPeriod(t *testing.T) {
	calls := 0
	err := sampler.Until(t.Context(), sampler.PixelStill, time.Millisecond, func(context.Context) (bool, error) {
		calls++
		return calls == 3, nil
	})
	if err != nil || calls != 3 {
		t.Fatalf("calls %d err %v", calls, err)
	}
}

func TestUntilStopsOnAProbeError(t *testing.T) {
	boom := errors.New("boom")
	if err := sampler.Until(t.Context(), sampler.CPURate, time.Millisecond, func(context.Context) (bool, error) { return false, boom }); !errors.Is(err, boom) {
		t.Fatalf("err %v", err)
	}
}

func TestUntilEndsWithItsContext(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer cancel()
	err := sampler.Until(ctx, sampler.ForeignServer, time.Hour, func(context.Context) (bool, error) { return false, nil })
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err %v", err)
	}
}

func TestWakeProbesWhenTheEventFiresNotAfterThePeriod(t *testing.T) {
	wake := make(chan struct{})
	probes := make(chan struct{}, 4)
	done := make(chan error, 1)
	go func() {
		n := 0
		done <- sampler.Wake(t.Context(), sampler.PixelStill, time.Hour, func() <-chan struct{} { return wake }, func(context.Context) (bool, error) {
			probes <- struct{}{}
			n++
			return n == 2, nil
		})
	}()
	<-probes // the probe at once
	wake <- struct{}{}
	<-probes
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func TestBackoffStepsAndRepeatsTheLast(t *testing.T) {
	b := sampler.Steps(sampler.Retry, 1, 2, 3)
	got := make([]time.Duration, 0, 5)
	for range 5 {
		got = append(got, b.Next())
	}
	want := []time.Duration{1, 2, 3, 3, 3}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("steps %v want %v", got, want)
		}
	}
	b.Reset()
	if b.Next() != 1 {
		t.Fatal("reset did not start again")
	}
	if (&sampler.Backoff{}).Next() != 0 {
		t.Fatal("the zero backoff must not wait")
	}
}

func TestDoublingStopsAtItsCeiling(t *testing.T) {
	b := sampler.Doubling(sampler.Retry, 5*time.Millisecond, time.Second)
	var last time.Duration
	for range 20 {
		d := b.Next()
		if d > time.Second || d < last {
			t.Fatalf("step %v after %v", d, last)
		}
		last = d
	}
	if last != time.Second {
		t.Fatalf("ends at %v", last)
	}
}

func TestPauseEndsWithItsContext(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := sampler.Pause(ctx, time.Hour); !errors.Is(err, context.Canceled) {
		t.Fatalf("err %v", err)
	}
	if err := sampler.Pause(t.Context(), time.Millisecond); err != nil {
		t.Fatal(err)
	}
}

func TestHeartbeatBeatsUntilItsContextEnds(t *testing.T) {
	// The third beat outlasts the period before it cancels, so a tick is always pending when ctx ends; select then picks the
	// tick or ctx.Done at random, and a Heartbeat that trusts select beats a fourth time in half the rounds.
	for round := range 24 {
		ctx, cancel := context.WithCancel(t.Context())
		beats := 0
		sampler.Heartbeat(ctx, sampler.Keepalive, time.Millisecond, func() {
			beats++
			if beats == 3 {
				time.Sleep(3 * time.Millisecond)
				cancel()
			}
		})
		if beats != 3 {
			t.Fatalf("round %d: beats %d after the context ended at 3", round, beats)
		}
	}
}

func TestStuckEndsOnlyWhenAQuestionStaysUnanswered(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		start, never := time.Now(), make(chan struct{})
		var asked atomic.Int32
		err := sampler.Stuck(t.Context(), sampler.Stalled, 5*time.Second, 12, func() {
			if asked.Add(1) == 100 { // 99 questions answered at once, then one that is not
				<-never
			}
		})
		if !errors.Is(err, sampler.ErrStuck) || asked.Load() != 100 || time.Since(start) != (100+12)*5*time.Second {
			t.Errorf("Stuck = %v after %d questions and %v", err, asked.Load(), time.Since(start))
		}
		close(never)
	})
}

func TestStuckWaitsForASlowAnswer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		ctx, cancel := context.WithTimeout(t.Context(), time.Hour)
		defer cancel()
		err := sampler.Stuck(ctx, sampler.Stalled, 5*time.Second, 12, func() { time.Sleep(55 * time.Second) })
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Errorf("answers that take 55 s of the 60 s: %v", err)
		}
		time.Sleep(time.Minute) // the last question's answer
	})
	if err := sampler.Stuck(t.Context(), sampler.Reason{}, time.Second, 1, func() {}); !errors.Is(err, sampler.ErrNoReason) {
		t.Errorf("no reason: %v", err)
	}
}

func TestPauseOrWakeEndsOnAnyOfItsWakes(t *testing.T) {
	a, b := make(chan struct{}), make(chan struct{})
	for name, wake := range map[string]chan struct{}{"first": a, "second": b} {
		done := make(chan error, 1)
		go func() { done <- sampler.PauseOrWake(t.Context(), time.Hour, a, nil, b) }()
		time.Sleep(10 * time.Millisecond)
		wake <- struct{}{}
		if err := <-done; err != nil {
			t.Fatalf("%s wake: %v", name, err)
		}
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := sampler.PauseOrWake(ctx, time.Hour, a, b); !errors.Is(err, context.Canceled) {
		t.Fatalf("err %v", err)
	}
	if err := sampler.PauseOrWake(t.Context(), time.Millisecond, a, b); err != nil {
		t.Fatal(err)
	}
}

// WaitOrWake ends its step's wait at the first wake, and still steps on: the next wait is the next step.
func TestBackoffWaitOrWakeEndsAtAWake(t *testing.T) {
	b := sampler.Steps(sampler.Retry, time.Hour, 2*time.Hour)
	wake := make(chan struct{})
	close(wake)
	if err := b.WaitOrWake(t.Context(), wake); err != nil {
		t.Fatalf("a wait woken at once = %v", err)
	}
	if next := b.Next(); next != 2*time.Hour {
		t.Errorf("after a woken wait the next step is %v, want 2h", next)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := b.WaitOrWake(ctx, nil); err == nil {
		t.Error("a wait whose ctx ended answered nil")
	}
}
