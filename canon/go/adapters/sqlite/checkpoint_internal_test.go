package sqlite

import (
	"context"
	"path/filepath"
	"testing"
	"time"
)

func testCheckpointer(t *testing.T, opts *Options) *checkpointer {
	t.Helper()
	path := filepath.Join(t.TempDir(), "c.sqlite")
	c, err := newCheckpointer(t.Context(), path, "file:"+path+"?_pragma=journal_mode(WAL)", opts)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

// PASSIVE runs that keep leaving frames behind (a reader holds them) are counted, and a full copy starts the count again.
func TestCheckpointsLeftBehindAreCounted(t *testing.T) {
	c := testCheckpointer(t, &Options{})
	defer func() { _ = c.close() }()
	c.run = func(context.Context) (int, int, error) { return 10, 5, nil }
	for range checkpointBehind {
		if err := c.once(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
	if c.behind != checkpointBehind || c.warned.IsZero() {
		t.Fatalf("behind %d warned %v", c.behind, c.warned)
	}
	c.run = func(context.Context) (int, int, error) { return 10, 10, nil }
	if err := c.once(t.Context()); err != nil || c.behind != 0 {
		t.Fatalf("a full copy: behind %d err %v", c.behind, err)
	}
}

// The checkpointer tunes its commit count toward runs of about checkpointFrames frames, within minCommits and maxCommits.
func TestCheckpointerPace(t *testing.T) {
	c := testCheckpointer(t, &Options{CheckpointCommits: 100})
	defer func() { _ = c.close() }()
	for _, step := range []struct {
		frames int
		want   int64
	}{{100, 200}, {checkpointFrames, 200}, {checkpointFrames * 3, 100}, {checkpointFrames * 2, 100}, {checkpointFrames / 4, 200}} {
		c.pace(step.frames)
		if got := c.after.Load(); got != step.want {
			t.Fatalf("after a run of %d frames: %d commits, want %d", step.frames, got, step.want)
		}
	}
	for range 40 {
		c.pace(0)
	}
	if got := c.after.Load(); got != maxCommits {
		t.Fatalf("an idle store: %d commits, want the ceiling %d", got, maxCommits)
	}
	for range 40 {
		c.pace(checkpointFrames * 100)
	}
	if got := c.after.Load(); got != minCommits {
		t.Fatalf("a flood of frames: %d commits, want the floor %d", got, minCommits)
	}
}

// A close stops a checkpoint that honours its context at once, and does not wait past checkpointClose for one that does not
// (an fsync on a stalled disk). Each case also runs with the test reading the first run's word late: on a loaded check box
// the test goroutine can be descheduled past that run (#3102's post-merge hung 600 s on an unbuffered, dropped send).
func TestCheckpointerCloseIsBounded(t *testing.T) {
	for _, stuck := range []bool{false, true} {
		for _, late := range []time.Duration{0, 50 * time.Millisecond} {
			c := testCheckpointer(t, &Options{CheckpointEvery: 5 * time.Millisecond})
			// entered keeps the first run's word until the test reads it; the run never waits on the test
			entered, release := make(chan struct{}, 1), make(chan struct{})
			c.run = func(ctx context.Context) (int, int, error) {
				select {
				case entered <- struct{}{}:
				default:
				}
				if stuck {
					<-release
				} else {
					<-ctx.Done()
				}
				return 0, 0, nil
			}
			c.start(t.Context())
			time.Sleep(late)
			select {
			case <-entered:
			case <-time.After(10 * time.Second):
				t.Fatalf("stuck=%v late=%v: the first checkpoint run never said it started", stuck, late)
			}
			start := time.Now()
			if err := c.close(); err != nil {
				t.Fatal(err)
			}
			took := time.Since(start)
			close(release)
			limit := 200 * time.Millisecond
			if stuck {
				limit = checkpointClose + 500*time.Millisecond
			}
			if took > limit {
				t.Fatalf("stuck=%v late=%v: close took %v, over %v", stuck, late, took, limit)
			}
		}
	}
}
