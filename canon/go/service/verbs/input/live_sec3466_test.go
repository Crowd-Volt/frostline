package inputverbs

// SEC-3466 reviewer probes (N1): a session change or the caller leaving ends a held or stalled pump, a stall that never
// ends is one record, home asks for no capture, ReadStalled is a stall, and a stall's error stays short whatever the read said.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/ports"
)

type probeScreen struct {
	ports.Observer
	fail    error
	hold    ports.SceneHold
	gone    atomic.Bool
	instant bool // AwaitPresent answers at once (a resident that answers every wait at once)
	mu      sync.Mutex
	count   uint64
	frames  atomic.Int64
	scenes  atomic.Int64
	waits   atomic.Int64
	checks  atomic.Int64
}

func (s *probeScreen) Scene(context.Context) ports.SceneHold {
	s.scenes.Add(1)
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.hold
}
func (s *probeScreen) Activity(context.Context) (uint64, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.count, true
}
func (s *probeScreen) AwaitPresent(ctx context.Context, _ uint64, wait time.Duration) error {
	s.waits.Add(1)
	if s.instant {
		s.mu.Lock()
		s.count++
		s.mu.Unlock()
		return nil
	}
	select {
	case <-ctx.Done():
	case <-time.After(wait):
	}
	return nil
}
func (s *probeScreen) Frame(context.Context) (ports.Pixels, error) {
	s.frames.Add(1)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.fail != nil {
		return ports.Pixels{}, s.fail
	}
	return ports.Pixels{RGBA: make([]byte, 16), Width: 2, Height: 2}, nil
}
func (s *probeScreen) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return s.Read(ctx, false)
}

func (s *probeScreen) LastChangeAge(context.Context) (time.Duration, bool) { return 0, false }
func (s *probeScreen) Check(context.Context) error {
	s.checks.Add(1)
	if s.gone.Load() {
		return errors.New("stale")
	}
	return nil
}

type countWriter struct {
	buf   bytes.Buffer
	mu    sync.Mutex
	lines int
}

func (w *countWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.lines += bytes.Count(p, []byte("\n"))
	return w.buf.Write(p)
}

func runProbe(t *testing.T, s *probeScreen, limit time.Duration) (time.Duration, *countWriter, error) {
	t.Helper()
	w := &countWriter{}
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	start := time.Now()
	done := make(chan error, 1)
	go func() { _, err := pump(ctx, s, &liveOut{w: w}); done <- err }()
	err := <-done
	return time.Since(start), w, err
}

// A session change while the app is held home ends the pump (Check runs on the hold path too).
func TestSEC3466SessionChangeDuringHomeEnds(t *testing.T) {
	s := &probeScreen{hold: ports.SceneHome}
	s.gone.Store(true)
	took, _, err := runProbe(t, s, 8*time.Second)
	t.Logf("MEASURED home+gone: ended after %v err=%v checks=%d", took, err, s.checks.Load())
	if err == nil || !strings.Contains(err.Error(), "session changed") {
		t.Fatalf("held pump outlived a session change: %v after %v", err, took)
	}
}

// A session change while the display stalls ends the pump.
func TestSEC3466SessionChangeDuringStallEnds(t *testing.T) {
	s := &probeScreen{fail: timedOut()}
	s.gone.Store(true)
	took, _, err := runProbe(t, s, 8*time.Second)
	t.Logf("MEASURED stall+gone: ended after %v err=%v", took, err)
	if err == nil || !strings.Contains(err.Error(), "session changed") {
		t.Fatalf("stalled pump outlived a session change: %v after %v", err, took)
	}
}

// The caller leaving ends a held or stalled pump promptly.
func TestSEC3466CallerLeavingEndsHeldAndStalled(t *testing.T) {
	for name, s := range map[string]*probeScreen{"home": {hold: ports.SceneHome}, "locked": {hold: ports.SceneLocked}, "stalled": {fail: timedOut()}} {
		w := &countWriter{}
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan error, 1)
		go func() { _, err := pump(ctx, s, &liveOut{w: w}); done <- err }()
		time.Sleep(300 * time.Millisecond)
		at := time.Now()
		cancel()
		select {
		case err := <-done:
			t.Logf("MEASURED %s: pump returned %v after cancel, err=%v", name, time.Since(at), err)
			if err != nil {
				t.Errorf("%s: caller leaving is an error: %v", name, err)
			}
		case <-time.After(3 * time.Second):
			t.Fatalf("%s: pump outlived the caller", name)
		}
	}
}

// Rate and records of a stall that never ends, with a real-paced wait and with a resident answering every wait at once.
func TestSEC3466StallRateAndRecords(t *testing.T) {
	for _, instant := range []bool{false, true} {
		s := &probeScreen{fail: timedOut(), instant: instant}
		took, w, err := runProbe(t, s, 3*time.Second)
		t.Logf("MEASURED stall instant=%v over %v: frames=%d scenes=%d waits=%d checks=%d records=%d err=%v",
			instant, took.Round(time.Millisecond), s.frames.Load(), s.scenes.Load(), s.waits.Load(), s.checks.Load(), w.lines, err)
		if w.lines != 1 {
			t.Errorf("a stall that never ends wrote %d records, want 1", w.lines)
		}
	}
	for _, instant := range []bool{false, true} {
		s := &probeScreen{hold: ports.SceneHome, instant: instant}
		took, w, _ := runProbe(t, s, 3*time.Second)
		t.Logf("MEASURED home instant=%v over %v: frames=%d scenes=%d waits=%d records=%d",
			instant, took.Round(time.Millisecond), s.frames.Load(), s.scenes.Load(), s.waits.Load(), w.lines)
		if s.frames.Load() != 0 {
			t.Errorf("home: %d captures asked of a display that serves none", s.frames.Load())
		}
	}
}

// The stall error is the read's text as it came: how long can it be?
func TestSEC3466StallErrorLength(t *testing.T) {
	long := strings.Repeat("\x01", 2<<20)
	s := &probeScreen{fail: &ports.ReadError{Kind: ports.ReadTimedOut, Cause: errors.New(`resident control "timeout": ` + strings.TrimSpace(quote(long)))}}
	_, w, _ := runProbe(t, s, 1500*time.Millisecond)
	first, _, _ := bytes.Cut(w.buf.Bytes(), []byte("\n"))
	t.Logf("MEASURED stalled record line with a 2 MiB resident message: %d bytes (live.py MAX_LINE 1 MiB)", len(first))
	if len(first) == 0 || len(first) >= 1<<10 || bytes.Contains(first, []byte(`\\x01`)) {
		t.Fatalf("the stall record is %d bytes or carries the read's text: %.200q", len(first), first)
	}
}

func quote(s string) string { return fmt.Sprintf("%q", s) }

// A stall the resident reports with a read state (ReadStalled) is waited out like a timeout.
func TestSEC3466ReadStalledIsAStall(t *testing.T) {
	s := &probeScreen{fail: &ports.ReadError{Kind: ports.ReadStalled, State: "no-pickup"}}
	_, w, err := runProbe(t, s, 1500*time.Millisecond)
	if err != nil || !strings.Contains(w.buf.String(), `"screen":"stalled"`) {
		t.Fatalf("ReadStalled: err=%v stream=%q", err, w.buf.String())
	}
}
