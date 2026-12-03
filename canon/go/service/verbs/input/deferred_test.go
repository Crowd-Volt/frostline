package inputverbs_test

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/locator"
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

// An input that is --no-settle answers after delivery and says its settle goes on: settled false, no effect in the call, and the watch is the
// server's tail, which ends with the effect the call would have carried.
func TestAnInputAnswersAfterDeliveryAndTheSettleGoesOnInTheTail(t *testing.T) {
	for name, argv := range map[string][]string{
		"swipe": {"swipe", "200", "700", "200", "300", "600", "--curve", "pan", "--no-settle"},
		"key":   {"key", "return", "--no-settle"},
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.track = true
			got := b.run("d", argv...)
			if got.reply["ok"] != true || got.reply["settled"] != false || got.reply["effect"] != nil {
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

// By default, and with --expect-*, the wait is in the call. --no-settle leaves it to the server where it can carry it.
func TestSettleAndACheckKeepTheWaitInTheCall(t *testing.T) {
	for name, argv := range map[string][]string{
		"settle": {"key", "return"},
		"expect": {"key", "return", "--expect-visible", "Done"},
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.track = true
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
	b.track = true
	got := b.run("n", "key", "return", "--no-settle")
	if len(b.tails) != 1 || got.reply["settled"] != false || got.reply["effect"] != nil {
		t.Fatalf("--no-settle: %s, %d tails", got.raw, len(b.tails))
	}
	// --no-settle on a call the server cannot follow up watches nothing.
	plain := newBox(t)
	got = plain.run("p", "key", "return", "--no-settle")
	if got.reply["settled"] != nil || got.reply["effect"] != nil {
		t.Fatalf("--no-settle without a tail: %s", got.raw)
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
	b.track = true
	got := b.run("t", "type", "hello", "--no-settle")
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
