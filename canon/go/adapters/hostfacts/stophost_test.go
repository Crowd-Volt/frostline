package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/internal/events"
	"frostline/ports"
)

// stopBox is a state folder with one device (d1), a session record per device and the units thawed.
type stopBox struct {
	now    time.Time
	docs   map[string]map[string]any
	t      *testing.T
	state  string
	thawed []string
	fg     bool
}

func newStopBox(t *testing.T) *stopBox {
	t.Helper()
	b := &stopBox{t: t, state: t.TempDir(), docs: map[string]map[string]any{}, now: time.Unix(1_800_000_000, 0)}
	for _, d := range []string{"devices/d1", "devices/bgcache"} {
		if err := os.MkdirAll(filepath.Join(b.agent(), d), 0o750); err != nil {
			t.Fatal(err)
		}
	}
	return b
}

func (b *stopBox) agent() string { return filepath.Join(b.state, "frostline-agent") }
func (b *stopBox) d1() string    { return filepath.Join(b.agent(), "devices", "d1") }

func (b *stopBox) stopper() *Stopper {
	return &Stopper{
		State:    b.state,
		Records:  b,
		Thaw:     func(_ context.Context, unit string) error { b.thawed = append(b.thawed, unit); return nil },
		Now:      func() time.Time { return b.now },
		LockWait: 300 * time.Millisecond,
	}
}

func (b *stopBox) OfDevice(_ context.Context, device string) ([]byte, bool, error) {
	doc, ok := b.docs[device]
	if !ok {
		return nil, false, nil
	}
	raw, err := json.Marshal(doc)
	if err != nil {
		return nil, false, fmt.Errorf("the fake record: %w", err)
	}
	return raw, true, nil
}

func (b *stopBox) ForegroundLive(context.Context) (bool, error) { return b.fg, nil }

func (b *stopBox) Starting(context.Context) (bool, error) { return b.fg, nil }
func (b *stopBox) DeviceUp(context.Context) (bool, error) { return b.fg, nil }

func (b *stopBox) write(path, text string) {
	b.t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		b.t.Fatal(err)
	}
}

func (b *stopBox) read(path string) string {
	b.t.Helper()
	got, err := os.ReadFile(path) //nolint:gosec // a file of the test's own temporary state
	if err != nil {
		return "<none>"
	}
	return string(got)
}

func (b *stopBox) generating() {
	b.t.Helper()
	if err := os.MkdirAll(filepath.Join(b.state, "protected", "dyld", "gen.staging-1"), 0o750); err != nil {
		b.t.Fatal(err)
	}
}

func (b *stopBox) frozen(rec map[string]any) {
	raw, _ := json.Marshal(rec)
	b.write(filepath.Join(b.agent(), "bgcache.frozen"), string(raw)+"\n")
}

func epochOf(e *int) int {
	if e == nil {
		return -1
	}
	return *e
}

// The begin of a device's stop withdraws its refill and bumps its epoch under the pool lock, as the warm pool reads them
// (frostline_warm_pool._pool_refill_decision: tests/test_warm_pool_auto.go_down_begin is this side).
func TestBeginWithdrawsTheRefillAndBumpsTheEpoch(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1", "t_up": 100.0}
	b.write(filepath.Join(b.d1(), "pool-refill.json"), `{"token":"x"}`)
	b.write(filepath.Join(b.d1(), "pool-epoch"), "3")
	got, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{Why: "test"})
	if err != nil || epochOf(got.PoolEpoch) != 4 || got.Overlay {
		t.Fatalf("begin = %+v (epoch %d), %v", got, epochOf(got.PoolEpoch), err)
	}
	if b.read(filepath.Join(b.d1(), "pool-refill.json")) != "<none>" || b.read(filepath.Join(b.d1(), "pool-epoch")) != "4" {
		t.Fatalf("refill %q, epoch %q", b.read(filepath.Join(b.d1(), "pool-refill.json")), b.read(filepath.Join(b.d1(), "pool-epoch")))
	}
	if _, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{}); err != nil {
		t.Fatal(err)
	}
	if got := b.read(filepath.Join(b.d1(), "pool-epoch")); got != "5" {
		t.Fatalf("a second down's epoch is %q, want 5 (it fences the first down's refill)", got)
	}
}

// A stop meant for another session, or of a developer overlay, leaves the pool as it is; the solo device has no pool.
func TestBeginLeavesThePoolOfASessionItDoesNotMean(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s2", "t_up": 200.0}
	b.write(filepath.Join(b.d1(), "pool-refill.json"), `{}`)
	b.write(filepath.Join(b.d1(), "pool-epoch"), "3")
	before := 150.0
	for _, w := range []ports.StopSpec{{Session: "s1"}, {StartedBefore: &before}} {
		got, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, w)
		if err != nil || got.PoolEpoch != nil {
			t.Fatalf("%+v: begin = %+v, %v", w, got, err)
		}
	}
	b.docs["d1"]["dev_overlay"] = true
	b.frozen(map[string]any{"unit": "u", "since": 1_800_000_000.0 - 10})
	got, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
	if err != nil || got.PoolEpoch != nil || !got.Overlay {
		t.Fatalf("overlay: begin = %+v, %v", got, err)
	}
	if len(b.thawed) != 0 || b.read(filepath.Join(b.agent(), "bgcache.frozen")) == "<none>" {
		t.Fatalf("an overlay's stop touched the background build: thawed %v (its pause is due: outside the generation)", b.thawed)
	}
	if b.read(filepath.Join(b.d1(), "pool-refill.json")) != "{}" || b.read(filepath.Join(b.d1(), "pool-epoch")) != "3" {
		t.Fatal("a stop that means another session changed the pool")
	}
	b.docs[""] = map[string]any{"id": "solo1"}
	if got, err := b.stopper().Begin(t.Context(), ports.RunAs{Solo: true}, ports.StopSpec{}); err != nil || got.PoolEpoch != nil {
		t.Fatalf("solo: begin = %+v, %v", got, err)
	}
	if _, err := os.Stat(filepath.Join(b.agent(), "pool.lock")); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("the solo device's begin took a pool lock")
	}
}

// #2206: a launch a restart made is the old one continued, so a stop meant for the old one (the keeper's --started-before)
// withdraws the pool's refill too, as the verb then stops it (domain/lifecycle.DownMismatch decides both).
func TestBeginMeansARestartedLaunchAsTheOneItContinues(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1", "t_up": 200.0, "continues_t_up": 100.0}
	before := 150.0
	got, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{StartedBefore: &before})
	if err != nil || epochOf(got.PoolEpoch) != 1 {
		t.Fatalf("begin = %+v, %v", got, err)
	}
}

// A begin that cannot take the pool lock stops nothing and says so (lab 3 v198, REVIEW-1266 P1-4).
func TestBeginRefusesBusyWhileThePoolLockIsHeld(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	b.write(filepath.Join(b.d1(), "pool-epoch"), "3")
	f, err := os.OpenFile(filepath.Join(b.d1(), "pool.lock"), os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if lockErr := syscall.Flock(int(f.Fd()), syscall.LOCK_EX); lockErr != nil {
		t.Fatal(lockErr)
	}
	_, err = b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
	var refused *ports.StopFailure
	if !errors.As(err, &refused) || refused.Class != "busy" ||
		refused.Message != "this device's pool lock stayed held for 30.0 s (a refill, up or down is deciding); nothing was stopped" ||
		string(refused.Fields["next"]) != `"frostline --device d1 down"` {
		t.Fatalf("err = %v (%+v)", err, refused)
	}
	if b.read(filepath.Join(b.d1(), "pool-epoch")) != "3" {
		t.Fatal("a refused begin bumped the epoch")
	}
}

// The background device's own stop thaws its unit first (a frozen unit takes no stop signal) and adds the pause to the build's
// frozen time, keeping the rest of the build record as the worker wrote it.
func TestBeginOfTheBackgroundDeviceThawsIt(t *testing.T) {
	b := newStopBox(t)
	b.docs["bgcache"] = map[string]any{"id": "bgcache-1"}
	b.generating()
	b.frozen(map[string]any{"unit": "app-bg.service", "since": 1_799_999_990.0, "launching": true, "t": 1_799_999_999.0, "pid": os.Getpid(), "ino": ownInode()})
	b.write(filepath.Join(b.agent(), "bgcache.json"), "{\n \"frozen_s\": 2.5,\n \"kit\": \"canon-é\",\n \"n\": 3\n}\n")
	if _, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "bgcache", Solo: true}, ports.StopSpec{}); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"app-bg.service"}) || b.read(filepath.Join(b.agent(), "bgcache.frozen")) != "<none>" {
		t.Fatalf("thawed %v, frozen %q", b.thawed, b.read(filepath.Join(b.agent(), "bgcache.frozen")))
	}
	if got, want := b.read(filepath.Join(b.agent(), "bgcache.json")), "{\n \"frozen_s\": 12.5,\n \"kit\": \"canon-\\u00e9\",\n \"n\": 3\n}\n"; got != want {
		t.Fatalf("build record\n%s\nwant (as frostline_core._bg_write writes it)\n%s", got, want)
	}
}

// ownInode is the pidfs inode of this process, as a record of Python's keeps it beside the pid (0 on a kernel without one).
func ownInode() uint64 {
	ino, _ := events.Inode(os.Getpid())
	return ino
}

// Another device's stop resumes the build only when its pause is due: not while a launch boots, nor while its hold runs and a
// foreground session lives; at once outside the generation.
func TestBeginReleasesTheBackgroundBuildOnlyWhenDue(t *testing.T) {
	now := 1_800_000_000.0
	cases := []struct {
		rec        map[string]any
		name       string
		generating bool
		fg         bool
		thaw       bool
	}{
		{map[string]any{"unit": "u", "launching": true, "t": now - 10, "pid": os.Getpid(), "ino": ownInode(), "since": now - 10}, "a launch is booting", true, false, false},
		{map[string]any{"unit": "u", "launching": true, "t": now - 10, "pid": os.Getpid(), "ino": ownInode() + 1, "since": now - 10}, "another process has the launch's pid", true, false, true},
		{map[string]any{"unit": "u", "since": now - 10}, "outside the generation", false, true, true},
		{map[string]any{"unit": "u", "since": now - 10, "hold_until": now + 5}, "its hold runs, a session lives", true, true, false},
		{map[string]any{"unit": "u", "since": now - 10, "hold_until": now - 1}, "its hold ended, a session lives", true, true, false},
		{map[string]any{"unit": "u", "since": now - 10, "hold_until": now - 1}, "its hold ended, nothing lives", true, false, true},
		{map[string]any{"unit": "u", "since": now - 200, "hold_until": now + 5}, "its frozen time is used up", true, true, true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			b := newStopBox(t)
			b.docs["d1"], b.fg = map[string]any{"id": "s1"}, c.fg
			if c.generating {
				b.generating()
			}
			b.frozen(c.rec)
			if _, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{}); err != nil {
				t.Fatal(err)
			}
			if (len(b.thawed) == 1) != c.thaw {
				t.Fatalf("thawed %v, want thaw=%v", b.thawed, c.thaw)
			}
		})
	}
}

// The end of a stop holds a paused build BG_HOLD_S more inside its generation (within BG_FROZEN_MAX_S), and resumes it otherwise.
func TestEndHoldsThePausedBuildOrResumesIt(t *testing.T) {
	b := newStopBox(t)
	if err := b.stopper().End(t.Context(), ports.RunAs{Device: "d1"}); err != nil || len(b.thawed) != 0 {
		t.Fatalf("no pause: %v, thawed %v", err, b.thawed)
	}
	since := 1_800_000_000.0 - 100
	b.frozen(map[string]any{"unit": "u", "since": since, "launching": true})
	b.write(filepath.Join(b.agent(), "bgcache.json"), `{"frozen_s": 10}`)
	b.generating()
	if err := b.stopper().End(t.Context(), ports.RunAs{Device: "d1"}); err != nil {
		t.Fatal(err)
	}
	var rec map[string]any
	if err := json.Unmarshal([]byte(b.read(filepath.Join(b.agent(), "bgcache.frozen"))), &rec); err != nil {
		t.Fatal(err)
	}
	if rec["launching"] != false || rec["hold_until"] != since+110 || len(b.thawed) != 0 {
		t.Fatalf("held as %v (thawed %v); want launching false, hold_until since+120-10", rec, b.thawed)
	}
	if err := os.RemoveAll(filepath.Join(b.state, "protected")); err != nil {
		t.Fatal(err)
	}
	if err := b.stopper().End(t.Context(), ports.RunAs{Device: "d1"}); err != nil || !slices.Equal(b.thawed, []string{"u"}) {
		t.Fatalf("outside the generation: %v, thawed %v", err, b.thawed)
	}
}

// REV-2225: the core's stops run at once in one process, so the records they replace never share a temporary file; a torn
// bgcache.frozen reads as no pause and leaves the build frozen.
func TestConcurrentRecordWritesNeverTear(t *testing.T) {
	b := newStopBox(t)
	s := b.stopper()
	const writers, rounds = 8, 400
	frozen, build := filepath.Join(b.agent(), "bgcache.frozen"), filepath.Join(b.agent(), "bgcache.json")
	for r := range rounds {
		var wg sync.WaitGroup
		for w := range writers {
			wg.Go(func() {
				rec := map[string]any{"unit": "app-bg.service", "since": float64(r), "writer": w, "pad": string(make([]byte, 64*w))}
				s.writeFrozen(rec)
				s.writeBuild(rec)
			})
		}
		wg.Wait()
		for _, p := range []string{frozen, build} {
			if !json.Valid([]byte(b.read(p))) {
				t.Fatalf("round %d: %s is torn: %q", r, filepath.Base(p), b.read(p))
			}
		}
	}
	entries, err := os.ReadDir(b.agent())
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range entries {
		if n := e.Name(); n != "bgcache.frozen" && n != "bgcache.json" && n != "devices" {
			t.Fatalf("a temporary file is left: %s", n)
		}
	}
	if st, err := os.Stat(frozen); err != nil || st.Mode().Perm() != 0o644 {
		t.Fatalf("bgcache.frozen mode %v, %v; the worker reads it as this user (0644, as Python wrote it)", st.Mode(), err)
	}
}

// Two devices' downs at once (one of them the background device's own) thaw a paused build once and add its pause to the build's frozen time once.
func TestConcurrentDownsCountAPauseOnce(t *testing.T) {
	b := newStopBox(t)
	b.frozen(map[string]any{"unit": "u", "since": 1_800_000_000.0 - 10})
	b.write(filepath.Join(b.agent(), "bgcache.json"), `{"frozen_s": 0}`)
	var mu sync.Mutex
	s := b.stopper()
	s.Thaw = func(context.Context, string) error {
		time.Sleep(20 * time.Millisecond)
		mu.Lock()
		defer mu.Unlock()
		b.thawed = append(b.thawed, "u")
		return nil
	}
	var wg sync.WaitGroup
	wg.Go(func() {
		if err := s.End(t.Context(), ports.RunAs{Device: "d1"}); err != nil {
			t.Error(err)
		}
	})
	wg.Go(func() {
		if _, err := s.Begin(t.Context(), ports.RunAs{Device: "bgcache", Solo: true}, ports.StopSpec{}); err != nil {
			t.Error(err)
		}
	})
	wg.Wait()
	if got := b.read(filepath.Join(b.agent(), "bgcache.json")); len(b.thawed) != 1 || got != "{\n \"frozen_s\": 10.0\n}\n" {
		t.Fatalf("thawed %v, build record %q; want one thaw and frozen_s 10.0", b.thawed, got)
	}
}

// The lab route's stop leaves a paused background build as it is: no thaw at its begin or end, the pause record untouched.
func TestAStopWithNoBackgroundLeavesThePausedBuildAlone(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	rec := map[string]any{"unit": "u", "since": 1_800_000_000.0 - 10, "hold_until": 1_800_000_000.0 - 1}
	b.frozen(rec)
	before := b.read(filepath.Join(b.agent(), "bgcache.frozen"))
	s := b.stopper()
	s.NoBackground = true
	if _, err := s.Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{}); err != nil {
		t.Fatal(err)
	}
	if err := s.End(t.Context(), ports.RunAs{Device: "d1"}); err != nil {
		t.Fatal(err)
	}
	if len(b.thawed) != 0 || b.read(filepath.Join(b.agent(), "bgcache.frozen")) != before {
		t.Fatalf("thawed %v, frozen %q", b.thawed, b.read(filepath.Join(b.agent(), "bgcache.frozen")))
	}
}
