package inputverbs_test

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/locator"
	"frostline/domain/observe"
)

func previous(t *testing.T, b *box) map[string]any {
	t.Helper()
	if len(b.tails) != 1 {
		t.Fatalf("%d settle watches handed over, want 1", len(b.tails))
	}
	tail := b.tails[0](t.Context())
	if tail == nil {
		t.Fatal("the settle watch found nothing")
	}
	var out map[string]any
	if err := json.Unmarshal(tail.JSON, &out); err != nil {
		t.Fatalf("%v: %s", err, tail.JSON)
	}
	if !strings.HasPrefix(tail.Line, "  ↳ previous ") {
		t.Fatalf("human line %q", tail.Line)
	}
	return out
}

// An input answers at its first effect and says its settle goes on: settled false, first_effect_ms, no effect in the call, and the
// watch is the server's tail, which ends with the effect the call would have carried.
func TestAnInputAnswersAtItsFirstEffectAndTheSettleGoesOnInTheTail(t *testing.T) {
	for name, argv := range map[string][]string{
		"swipe": {"swipe", "200", "700", "200", "300", "600", "--curve", "pan"},
		"key":   {"key", "return"},
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.track, b.moves = true, true
			got := b.run("d", argv...)
			if got.reply["ok"] != true || got.reply["settled"] != false || got.reply["effect"] != nil || got.reply["first_effect_ms"] == nil {
				t.Fatalf("reply %s", got.raw)
			}
			has(t, got, "previous_input")
			later := previous(t, b)
			if later["cmd"] != name || later["id"] != "d" || later["settled"] != true || later["effect"] == nil {
				t.Fatalf("previous input %v", later)
			}
		})
	}
}

// An input whose whole effect is one frame, drawn before the call answered, settles in the tail on the wait the call began: the
// tail still knows the screen changed, so it neither waits out the unchanged window nor watches for a draw that already came,
// and says the screen changed (h2h 12-15: a look after a plain tap waited 2.2 s for "screen may be stale").
func TestTheTailGoesOnWithTheWaitThatSawTheFirstEffect(t *testing.T) {
	b := newBox(t)
	b.track, b.moves, b.once = true, true, true
	got := b.run("o", "key", "return")
	if got.reply["settled"] != false || got.reply["first_effect_ms"] == nil {
		t.Fatalf("reply %s", got.raw)
	}
	later := previous(t, b)
	effect, _ := later["effect"].(map[string]any)
	if later["settled"] != true || effect["screen_changed"] != true || effect["screen_may_be_stale"] != nil {
		t.Fatalf("previous input %v", later)
	}
	// quiet (134 ms) after the change, never the 700 ms unchanged window or the 1.5 s late-draw watch
	if ms, _ := later["settle_ms"].(float64); ms <= 0 || ms >= 700 {
		t.Fatalf("settle_ms %v", later["settle_ms"])
	}
}

// With --settle the wait is in the call. An input that shows no effect in the first-change window has had its whole settle in
// the call and answers as one that waited, with --expect-* too.
func TestSettleKeepsTheWaitInTheCall(t *testing.T) {
	for name, argv := range map[string][]string{
		"settle":           {"key", "return", "--settle"},
		"no effect":        {"key", "return"},
		"expect no effect": {"key", "return", "--expect-visible", "Done"},
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.track, b.moves = true, !strings.HasSuffix(name, "no effect")
			got := b.run("w", argv...)
			if len(b.tails) != 0 {
				t.Fatalf("%s handed its settle over", name)
			}
			if got.outcome.Err == nil && (got.reply["settled"] != true || got.reply["effect"] == nil) {
				t.Fatalf("reply %s", got.raw)
			}
		})
	}
	b := newBox(t)
	b.track, b.moves = true, true
	got := b.run("n", "key", "return")
	if len(b.tails) != 1 || got.reply["settled"] != false || got.reply["effect"] != nil {
		t.Fatalf("first effect: %s, %d tails", got.raw, len(b.tails))
	}
}

// --expect-* is judged once the input shows its first effect: the change proves the input landed, the judge waits for what was
// asked, and the rest of the settle is the server's tail, which the next call on the device waits for (h2h 12-15: a verified tap
// waited for the whole settle, then judged).
func TestACheckIsJudgedAfterTheFirstEffect(t *testing.T) {
	b := newBox(t)
	b.track, b.moves = true, true
	got := b.run("e", "key", "return", "--expect-visible", "Done")
	if got.outcome.Err != nil || got.reply["settled"] != false || got.reply["first_effect_ms"] == nil || got.reply["expect"] == nil {
		t.Fatalf("reply %s", got.raw)
	}
	if later := previous(t, b); later["settled"] != true || later["effect"] == nil {
		t.Fatalf("previous input %v", later)
	}
}

// `key back` is judged by the screen it lands on (a pop that completes only on the next input gets a nudge), so it never leaves its
// settle to a later call.
func TestBackJudgesTheScreenInTheCall(t *testing.T) {
	b := newBox(t)
	b.track = true
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), generalScreen()}}
	b.run("b", "key", "back")
	if len(b.tails) != 0 {
		t.Fatal("back handed its settle over")
	}
}

// A call the server cannot follow up (no Track) settles in the call, as before.
func TestWithoutATailTheSettleStaysInTheCall(t *testing.T) {
	b := newBox(t)
	got := b.run("k", "key", "return")
	if got.reply["settled"] != true || got.reply["effect"] == nil {
		t.Fatalf("reply %s", got.raw)
	}
}

// A type that leaves its settle to the server writes the run's record of the typed text when the screen has settled, so the
// `wait` that follows reads the echo the app drew, not the screen as it was at delivery (REVIEW-1810 N1).
func TestATypeKeepsItsRecordOfTheTextOnceTheScreenHasSettled(t *testing.T) {
	f := field("")
	b := typeBox(t, f)
	b.track, b.moves = true, true
	got := b.run("t", "type", "hello")
	has(t, got, `"ok":true`)
	if len(b.records.kept) != 0 {
		t.Fatalf("the record was written at delivery: %s", b.records.kept)
	}
	if len(b.tails) != 1 {
		t.Fatalf("%d settle watches", len(b.tails))
	}
	if tail := b.tails[0](t.Context()); tail == nil {
		t.Fatal("the watch found nothing")
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"kind": "type"`) {
		t.Fatalf("the record after the settle: %s", b.records.kept)
	}
}

// Each input verb hands what is left of its settle to the server once its first effect shows, so the server holds the device for
// the next input until the screen is still (cmd/frostline-core settle_tail_test.go). `key back` is the exception: it waits in
// the call (TestBackJudgesTheScreenInTheCall).
func TestEveryInputHandsItsSettleToTheNextCall(t *testing.T) {
	for name, run := range map[string]func(t *testing.T) (*box, *answer){
		"tap by label": func(t *testing.T) (*box, *answer) {
			b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
			b.track, b.moves = true, true
			got := b.run("l", "tap", "General")
			return b, got
		},
		"type": func(t *testing.T) (*box, *answer) {
			b := typeBox(t, field(""))
			b.track, b.moves = true, true
			got := b.run("t", "type", "hi")
			return b, got
		},
		"swipe": func(t *testing.T) (*box, *answer) {
			b := newBox(t)
			b.track, b.moves = true, true
			got := b.run("s", "swipe", "200", "700", "200", "300")
			return b, got
		},
		"key": func(t *testing.T) (*box, *answer) {
			b := newBox(t)
			b.track, b.moves = true, true
			got := b.run("k", "key", "return")
			return b, got
		},
	} {
		t.Run(name, func(t *testing.T) {
			b, got := run(t)
			if len(b.tails) != 1 || got.reply["settled"] != false || got.reply["first_effect_ms"] == nil || got.reply["effect"] != nil {
				t.Fatalf("%d tails: %s", len(b.tails), got.raw)
			}
		})
	}
}
