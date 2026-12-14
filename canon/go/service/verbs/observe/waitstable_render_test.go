package observeverbs

import (
	"strings"
	"testing"
	"time"
)

// A screen that has not drawn its first Metal frame shows its background, which looks still: RN Skia's Hue and Gooey compile 5-9
// shader libraries (~300 ms each) and "Shader's Gambit" draws its queen 1.9 s after the tap, and `wait --still --ms 2000` answered
// still on the blank background (MEASURED lab 9, sealed 4.38.37, 12-13). The app's Metal record (frames/render-pending, written by
// the Indium layer) now holds the verdict until that frame is on screen. Samples come 15 a second, so sample 30 is 2 s.

func blank(int) []painted { return []painted{{[4]int{0, 100, 402, 774}, 1}} }

// drawnAt is a blank screen that shows its scene from sample at on.
func drawnAt(at int) func(int) []painted {
	return func(i int) []painted {
		if i < at {
			return blank(i)
		}
		return []painted{{[4]int{0, 100, 402, 774}, 2}}
	}
}

func waitedMS(t *testing.T, got answer) float64 {
	t.Helper()
	if _, ok := got.body["waited_ms"]; !ok {
		t.Fatalf("no waited_ms: %s", got.stdout)
	}
	return got.number("waited_ms")
}

func TestWaitStillHoldsWhileTheFirstMetalFrameIsInFlight(t *testing.T) {
	t.Parallel()
	o := waiting(300, drawnAt(30))
	o.render = func(i int) (bool, uint64, bool) { return i < 30, 1, true }
	got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("ok") || !got.flag("still") {
		t.Fatalf("a frame that arrives is waited for: %s", got.stdout)
	}
	if ms := waitedMS(t, got); ms < 2900 {
		t.Fatalf("still at %g ms: before the frame (2000 ms) and its quiet second: %s", ms, got.stdout)
	}
}

func TestWaitStillHoldsAcrossGapsBetweenShaderCompiles(t *testing.T) {
	t.Parallel()
	// each compile is its own episode: 6 samples of work, one sample with nothing in flight, the next compile
	o := waiting(300, drawnAt(45))
	o.render = func(i int) (bool, uint64, bool) {
		if i >= 45 {
			return false, 7, true
		}
		return i%7 != 6, uint64(i/7 + 1), true //nolint:gosec // small index
	}
	got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("still") {
		t.Fatalf("%s", got.stdout)
	}
	if ms := waitedMS(t, got); ms < 3900 {
		t.Fatalf("still at %g ms, inside the compiles (3000 ms) or their quiet second: %s", ms, got.stdout)
	}
}

func TestWaitStillEndsAQuietSecondAfterWorkThatDrainsWithoutAFrame(t *testing.T) {
	t.Parallel()
	// offscreen or compute work: the episode ends with nothing shown, and the screen never changes
	o := waiting(300, blank)
	o.render = func(i int) (bool, uint64, bool) { return i < 15, 1, true }
	got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("still") {
		t.Fatalf("%s", got.stdout)
	}
	if ms := waitedMS(t, got); ms < 1900 || ms > 2300 {
		t.Fatalf("still at %g ms, want one quiet second after the work (1000 ms): %s", ms, got.stdout)
	}
}

func TestWaitStillIgnoresAnIdleOrUnreadableMetalRecord(t *testing.T) {
	t.Parallel()
	for name, render := range map[string]func(int) (bool, uint64, bool){
		"idle":       func(int) (bool, uint64, bool) { return false, 3, true },
		"unreadable": func(int) (bool, uint64, bool) { return true, 9, false }, // a guest cannot hold a wait with a bad record
		"none":       nil,
	} {
		o := waiting(300, blank)
		o.render = render
		got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15}`)
		if !got.flag("still") {
			t.Fatalf("%s: %s", name, got.stdout)
		}
		if ms := waitedMS(t, got); ms > 1300 {
			t.Errorf("%s: still at %g ms, want the quiet second alone", name, ms)
		}
	}
}

// A guest can write 1 forever: the record holds the verdict, never the deadline. The wait ends at its own limit and says why.
func TestWaitStillTimeoutSaysTheAppWasStillDrawing(t *testing.T) {
	t.Parallel()
	o := waiting(300, blank)
	o.render = func(int) (bool, uint64, bool) { return true, 1, true }
	got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":3}`)
	if got.str("error") != "timeout" || !strings.Contains(got.str("message"), "render work still pending") || !got.flag("render_pending") {
		t.Fatalf("a frame that never arrives: %s", got.stdout)
	}
	if took := o.clock.now.Sub(time.Unix(1000, 0)); took < 3*time.Second || took > 3500*time.Millisecond {
		t.Errorf("a stuck record ended the wait after %v, want its 3 s deadline", took)
	}
	o = waiting(300, blank)
	o.render = func(int) (bool, uint64, bool) { return true, 1, true }
	after := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15,"or_after":2}`)
	if !after.flag("ok") || after.flag("still") || !strings.Contains(after.str("note"), "render work still pending") {
		t.Errorf("--or-after with a stuck record: %s", after.stdout)
	}
	if next := got.str("next"); !strings.Contains(next, "--timeout") {
		t.Errorf("next: %s", next)
	}
}

// `wait --ms N` with nothing to wait for is a usage error, as before; its words now say what to use instead, since a script that
// hid this answer took its shot at once (the RN corpus's "blank" Skia scene, 12-07).
func TestBareWaitMsSaysToSleepOrAddStill(t *testing.T) {
	t.Parallel()
	got := serve(t, waiting(10, blank), "wait", `{"ms":15000}`)
	if got.flag("ok") || got.str("error") != "usage" {
		t.Fatalf("still a usage error: %s", got.stdout)
	}
	if m := got.str("message"); !strings.Contains(m, "wait --ms 15000 alone waits for nothing") || !strings.Contains(m, "sleep") {
		t.Errorf("message: %s", m)
	}
	if next := got.str("next"); !strings.Contains(next, "frostline wait --still --ms 15000") || !strings.Contains(next, "sleep N") {
		t.Errorf("next: %s", next)
	}
	if got := serve(t, waiting(10, blank), "wait", `{}`); !strings.Contains(got.str("message"), "wait what?") {
		t.Errorf("no --ms keeps its words: %s", got.stdout)
	}
}
