package pyruntime

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

func realWaiter() ports.Waiter {
	return ports.Waiter{Now: time.Now, Wait: func(ctx context.Context, d time.Duration) error {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(d):
			return nil
		}
	}}
}

// runnerAnswering plays the frame runner over the fixture's folder: the request for a freeze is answered, after delay, with a
// status that says frozen, written by rename as the real runner writes it.
func (f *stepFixture) runnerAnswering(t *testing.T, delay time.Duration) {
	t.Helper()
	go func() {
		for range 400 {
			names, _ := filepath.Glob(filepath.Join(f.control, "frostline-time-scale-*.req"))
			if len(names) > 0 {
				time.Sleep(delay)
				id := strings.TrimSuffix(strings.TrimPrefix(filepath.Base(names[0]), "frostline-time-scale-"), ".req")
				tmp := filepath.Join(f.control, ".status.tmp")
				_ = os.WriteFile(tmp, []byte(`{"id":"`+id+`","state":"frozen","step":-1}`), 0o600)
				_ = os.Rename(tmp, filepath.Join(f.control, "frostline-frame-step-"+id+".status"))
				return
			}
			time.Sleep(time.Millisecond)
		}
	}()
}

// A freeze is answered the moment the runner writes its status, not at the next look: the clock's look is an hour here, so only
// the folder's own wake can end the wait in time.
func TestFreezeIsWokenByTheRunnersStatus(t *testing.T) {
	f := newStepFixture(t)
	f.runner(t)
	folder := NewFolder(f.session, "", func(context.Context) (bool, error) { return true, nil })
	clock, isClock := NewClock(folder, realWaiter()).(*clockControl)
	if !isClock {
		t.Fatal("not the clock protocol")
	}
	defer clock.Close()
	clock.look = time.Hour
	f.runnerAnswering(t, 60*time.Millisecond)
	began := time.Now()
	_, status, fault := clock.Freeze(t.Context(), 60, 30)
	took := time.Since(began)
	if fault != nil || status.Str("state") != "frozen" {
		t.Fatalf("freeze: %v %v", status, fault)
	}
	if took < 50*time.Millisecond || took > 2*time.Second {
		t.Fatalf("the freeze took %v: the runner answers after 60 ms and the wait should end then", took)
	}
}
