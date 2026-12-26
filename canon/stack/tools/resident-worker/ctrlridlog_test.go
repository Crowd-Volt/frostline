package main

import (
	"encoding/json"
	"errors"
	"math/rand"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func state(t *testing.T, got map[string]any, err error, want string) {
	t.Helper()
	if err != nil || got["state"] != want {
		t.Fatalf("state %v (%v), want %s", got["state"], err, want)
	}
}

func code(err error) string {
	var ce *ctrlError
	if errors.As(err, &ce) {
		return ce.Code
	}
	return ""
}

func TestTheLogAnswersSeenTombstonedAndNotSeen(t *testing.T) {
	l := newRidLog()
	if !validEpoch(l.epoch) {
		t.Fatal(l.epoch)
	}
	r, err := l.seen(1, "a")
	state(t, r, err, "not_seen")
	if err := l.admit(1, 1, "a"); err != nil {
		t.Fatal(err)
	}
	r, err = l.seen(1, "a")
	state(t, r, err, "seen")
	if r["guest_receipt"] != nil {
		t.Fatal("a receipt before the injector answered")
	}
	l.finish(1, "a", map[string]any{"plan": 1, "injector": "done"})
	if r, _ := l.seen(1, "a"); r["guest_receipt"].(map[string]any)["injector"] != "done" {
		t.Fatal(r)
	}
	if err := l.admit(1, 1, "a"); code(err) != "duplicate" {
		t.Fatalf("duplicate admitted: %v", err)
	}
	if r, err := l.tombstone(1, 1, "b"); err != nil || r["state"] != "tombstoned" {
		t.Fatal(r, err)
	}
	if err := l.admit(1, 1, "b"); code(err) != "tombstoned" {
		t.Fatalf("a tombstoned request was admitted: %v", err)
	}
	if r, _ := l.tombstone(1, 1, "a"); r["state"] != "seen" || r["guest_receipt"] == nil {
		t.Fatal(r)
	}
	// a caller meaning another generation is refused under the log's lock, nothing recorded
	if err := l.admit(1, 2, "c"); code(err) != "stale-session" {
		t.Fatal(err)
	}
	if _, err := l.tombstone(1, 2, "c"); code(err) != "stale-session" {
		t.Fatal(err)
	}
	r, err = l.seen(1, "c")
	state(t, r, err, "not_seen")
	// a newer generation starts empty
	r, err = l.seen(2, "a")
	state(t, r, err, "not_seen")
	if err := l.admit(2, 2, "b"); err != nil {
		t.Fatal("the tombstone outlived its generation")
	}
}

// REVIEW-1422 H1: an ID that arrived never becomes admissible again; a full log refuses new IDs instead.
func TestAFullLogNeverForgetsAnID(t *testing.T) {
	defer func(i, r, tb int) { ridMaxIDs, ridMaxReceipts, ridMaxTombs = i, r, tb }(ridMaxIDs, ridMaxReceipts, ridMaxTombs)
	ridMaxIDs, ridMaxReceipts, ridMaxTombs = 3, 2, 2
	l := newRidLog()
	for i := range 3 {
		id := "r" + strconv.Itoa(i)
		if err := l.admit(1, 1, id); err != nil {
			t.Fatal(err)
		}
		l.finish(1, id, map[string]any{"plan": i + 1, "injector": "done"})
	}
	if err := l.admit(1, 1, "r3"); err == nil || code(err) != "busy" ||
		!strings.Contains(err.Error(), "relaunch the device: its input log is full; nothing was sent") {
		t.Fatalf("a full log took a new ID, or did not say what to do: %v", err)
	}
	for i := range 3 {
		id := "r" + strconv.Itoa(i)
		if err := l.admit(1, 1, id); code(err) != "duplicate" {
			t.Fatalf("%s was admitted again: %v", id, err)
		}
		r, err := l.seen(1, id)
		state(t, r, err, "seen")
		if r, _ := l.tombstone(1, 1, id); r["state"] != "seen" {
			t.Fatalf("%s tombstoned after it arrived: %v", id, r)
		}
	}
	if r, _ := l.seen(1, "r0"); r["guest_receipt"] != nil {
		t.Fatal("the oldest receipt was kept past the receipt bound")
	}
	if r, _ := l.seen(1, "r2"); r["guest_receipt"] == nil {
		t.Fatal("the newest receipt was dropped")
	}
	_, _ = l.tombstone(1, 1, "t1")
	_, _ = l.tombstone(1, 1, "t2")
	if _, err := l.tombstone(1, 1, "t3"); code(err) != "busy" {
		t.Fatalf("a full tombstone set took more: %v", err)
	}
}

// REVIEW-1422 H2: a call holding an older generation can neither reset the log back nor reopen its IDs.
func TestTheGenerationNeverGoesBack(t *testing.T) {
	l := newRidLog()
	if err := l.admit(2, 2, "x"); err != nil {
		t.Fatal(err)
	}
	if _, err := l.tombstone(2, 2, "y"); err != nil {
		t.Fatal(err)
	}
	for name, op := range map[string]func() error{
		"admit":     func() error { return l.admit(1, 1, "z") },
		"seen":      func() error { _, err := l.seen(1, "x"); return err },
		"tombstone": func() error { _, err := l.tombstone(1, 1, "z"); return err },
	} {
		if err := op(); code(err) != "stale-session" {
			t.Fatalf("%s at an older generation: %v", name, err)
		}
	}
	if err := l.admit(2, 2, "x"); code(err) != "duplicate" {
		t.Fatalf("the generation-2 ID was reopened: %v", err)
	}
	if err := l.admit(2, 2, "y"); code(err) != "tombstoned" {
		t.Fatalf("the generation-2 tombstone was lost: %v", err)
	}
}

// Property (REVIEW-1422): over random interleavings of generations, admissions, finishes, aborts, seen and tombstone,
// (1) an ID is admitted at most once per generation, (2) the log's generation never decreases, (3) an ID that arrived is
// never tombstoned, (4) not_seen is answered only for an ID that never arrived in that generation.
func TestRandomInterleavingsKeepAtMostOnce(t *testing.T) {
	defer func(i, r, tb int) { ridMaxIDs, ridMaxReceipts, ridMaxTombs = i, r, tb }(ridMaxIDs, ridMaxReceipts, ridMaxTombs)
	ridMaxIDs, ridMaxReceipts, ridMaxTombs = 6, 3, 3
	for seed := int64(1); seed <= 300; seed++ {
		runInterleaving(t, seed, 400)
	}
}

func FuzzRidLogInterleavings(f *testing.F) {
	f.Add(int64(1), uint16(200))
	f.Fuzz(func(t *testing.T, seed int64, steps uint16) {
		defer func(i, r, tb int) { ridMaxIDs, ridMaxReceipts, ridMaxTombs = i, r, tb }(ridMaxIDs, ridMaxReceipts, ridMaxTombs)
		ridMaxIDs, ridMaxReceipts, ridMaxTombs = 6, 3, 3
		runInterleaving(t, seed, int(steps%2000))
	})
}

func runInterleaving(t *testing.T, seed int64, steps int) {
	t.Helper()
	rng := rand.New(rand.NewSource(seed))
	l := newRidLog()
	type key struct {
		gen int
		id  string
	}
	arrived, tombed := map[key]bool{}, map[key]bool{}
	top := 0
	for range steps {
		gen := 1 + rng.Intn(4) // a call may carry any generation, older ones included (a delayed call)
		want := gen
		if rng.Intn(5) == 0 {
			want = 1 + rng.Intn(4)
		}
		id := "i" + strconv.Itoa(rng.Intn(10))
		k := key{gen, id}
		switch rng.Intn(5) {
		case 0, 1:
			err := l.admit(gen, want, id)
			if err == nil {
				if arrived[k] || tombed[k] || gen < top || want != gen {
					t.Fatalf("seed %d: %v admitted again (arrived %v, tombstoned %v, top %d)", seed, k, arrived[k], tombed[k], top)
				}
				arrived[k] = true
			}
		case 2:
			if rng.Intn(2) == 0 {
				l.finish(gen, id, map[string]any{"plan": 1, "injector": "done"})
			} else {
				l.finish(gen, id, nil) // an abort or a lost answer
			}
		case 3:
			r, err := l.seen(gen, id)
			if err == nil && r["state"] == "not_seen" && arrived[k] {
				t.Fatalf("seed %d: %v answered not_seen after it arrived", seed, k)
			}
		case 4:
			r, err := l.tombstone(gen, want, id)
			if err == nil && r["state"] == "tombstoned" {
				if arrived[k] {
					t.Fatalf("seed %d: %v tombstoned after it arrived", seed, k)
				}
				tombed[k] = true
			}
		}
		if l.gen < top {
			t.Fatalf("seed %d: the generation went back from %d to %d", seed, top, l.gen)
		}
		top = l.gen
	}
}

// callV2 sends a version-2 request on the fixture's one shared connection (a peer holds at most ctrlMaxPerPeer).
func callV2(t *testing.T, f *fixture, id int, method string, params map[string]any) map[string]any {
	t.Helper()
	b, err := frame(map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": params, "v": 2}, ctrlMaxRequest)
	if err != nil {
		t.Fatal(err)
	}
	if f.conn == nil {
		f.conn = f.dial(t)
	}
	return rawCall(t, f.conn, b)
}

func TestVersion2TapsAreLoggedDedupedAndTombstoned(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	epoch, gen := r["epoch"].(string), r["generation"].(float64)
	if r["v"] != 2.0 || !validEpoch(epoch) || gen != 1 {
		t.Fatalf("v2 ping %v", r)
	}
	if r := call(t, f.dial(t), 2, "ping", map[string]any{}); len(r["result"].(map[string]any)) != 1 {
		t.Fatalf("a v1 ping got the v2 shape: %v", r)
	}
	tap := func(id int, rid, ep string, g float64) map[string]any {
		return callV2(t, f, id, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": rid, "epoch": ep, "generation": g})
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	if r := tap(3, "intent-1", epoch, gen); r["result"] == nil {
		t.Fatal(r)
	}
	s := callV2(t, f, 4, "seen", map[string]any{"rid": "intent-1"})["result"].(map[string]any)
	if s["state"] != "seen" || s["guest_receipt"].(map[string]any)["injector"] != "done" || s["epoch"] != epoch {
		t.Fatal(s)
	}
	refusedWith := func(r map[string]any, code string) {
		t.Helper()
		if e, ok := r["error"].(map[string]any); !ok || e["code"] != code {
			t.Fatalf("want %s: %v", code, r)
		}
	}
	refusedWith(tap(5, "intent-1", epoch, gen), "duplicate")
	refusedWith(tap(6, "intent-2", "0123456789abcdef0123456789abcdef", gen), "stale-epoch")
	refusedWith(tap(7, "intent-2", epoch, gen+1), "stale-session")
	// a tombstone for another epoch or generation records nothing
	refusedWith(callV2(t, f, 11, "tombstone", map[string]any{"rid": "intent-2", "epoch": "0123456789abcdef0123456789abcdef", "generation": gen}), "stale-epoch")
	refusedWith(callV2(t, f, 12, "tombstone", map[string]any{"rid": "intent-2", "epoch": epoch, "generation": gen + 1}), "stale-session")
	if s := callV2(t, f, 13, "seen", map[string]any{"rid": "intent-2"})["result"].(map[string]any); s["state"] != "not_seen" {
		t.Fatalf("a fenced-off tombstone was recorded: %v", s)
	}
	if s := callV2(t, f, 14, "tombstone", map[string]any{"rid": "intent-2", "epoch": epoch, "generation": gen})["result"].(map[string]any); s["state"] != "tombstoned" {
		t.Fatal(s)
	}
	refusedWith(tap(15, "intent-2", epoch, gen), "tombstoned")
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-2.bin")); err == nil {
		t.Fatal("a refused v2 tap wrote a plan")
	}
	if s := callV2(t, f, 16, "seen", map[string]any{"rid": "intent-3"})["result"].(map[string]any); s["state"] != "not_seen" {
		t.Fatal(s)
	}
	// v1 never reaches the log methods; v2 taps must carry all three identities
	for _, bad := range []string{
		`{"jsonrpc":"2.0","id":1,"method":"seen","params":{"rid":"a"}}`,
		`{"jsonrpc":"2.0","id":1,"method":"tap","params":{"x":1,"y":1,"hold_ms":0},"v":2}`,
		`{"jsonrpc":"2.0","id":1,"method":"seen","params":{"rid":"a b"},"v":2}`,
		`{"jsonrpc":"2.0","id":1,"method":"tombstone","params":{"rid":"a"},"v":2}`,
	} {
		var m map[string]any
		_ = json.Unmarshal([]byte(bad), &m)
		b, _ := frame(m, ctrlMaxRequest)
		if r := rawCall(t, f.dial(t), b); r != nil {
			t.Errorf("answered %s: %v", bad, r)
		}
	}
}

func TestAPlanThatMayHaveBeenWrittenIsSeenWithoutReceipt(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	// the plan is written, but the injector's answer is not an outcome: the tap fails after the plan may have run
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": 7})
	tap := callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "i", "epoch": r["epoch"], "generation": r["generation"]})
	if e, ok := tap["error"].(map[string]any); !ok || e["code"] != "outcome-unknown" {
		t.Fatal(tap) // published, then no usable answer: the caller cannot know what was sent
	}
	if s := callV2(t, f, 3, "seen", map[string]any{"rid": "i"})["result"].(map[string]any); s["state"] != "seen" || s["guest_receipt"] != nil {
		t.Fatal(s)
	}
}

// REVIEW-1422 H3: one version-2 ID publishes at most one plan. An injector "abort" may follow published input, so it is
// never retried; the answer is outcome-unknown, and the guest's status is kept only as evidence.
func TestAVersion2TapIsPublishedOnceEvenOnAnAbort(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "abort"})
	tap := callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "once", "epoch": r["epoch"], "generation": r["generation"]})
	e, ok := tap["error"].(map[string]any)
	if !ok || e["code"] != "outcome-unknown" || e["data"].(map[string]any)["guest_status"] != "abort" {
		t.Fatal(tap)
	}
	time.Sleep(300 * time.Millisecond) // a retry would have published plan 2 by now
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-2.bin")); err == nil {
		t.Fatal("a second plan was published for one request ID")
	}
	s := callV2(t, f, 3, "seen", map[string]any{"rid": "once"})["result"].(map[string]any)
	if s["state"] != "seen" || s["guest_receipt"].(map[string]any)["injector"] != "abort" {
		t.Fatal(s)
	}
}

// "done" for a tap that nothing took was a tap nobody felt: the app's window was gone, or a UI test's finger was down.
func TestATapNothingTookSaysSoAndIsPublishedOnce(t *testing.T) {
	for status, says := range map[string]string{"no-window": "nothing took the input: the window it was for is not on the screen",
		"finger-down": "nothing took the input: a UI test holds its finger"} {
		t.Run(status, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
			answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"plan": 1, "status": status, "errno": 6})
			tap := callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "gone", "epoch": r["epoch"], "generation": r["generation"]})
			e, ok := tap["error"].(map[string]any)
			if !ok || e["code"] != "outcome-unknown" || !strings.HasPrefix(e["message"].(string), says) ||
				e["data"].(map[string]any)["guest_status"] != status || e["data"].(map[string]any)["not_taken"] != true {
				t.Fatal(tap)
			}
			time.Sleep(300 * time.Millisecond) // a retry would have published plan 2 by now
			if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-2.bin")); err == nil {
				t.Fatal("a second plan was published for one request ID")
			}
		})
	}
}

// Recovery settlement (VERIFY-1422): no answer the device can give settles Delivered, whatever guest_receipt says.
func TestNoDeviceAnswerSettlesDelivered(t *testing.T) {
	const epoch = "0123456789abcdef0123456789abcdef"
	receipts := []any{nil, map[string]any{"plan": 1, "injector": "done"}}
	for _, st := range []string{"seen", "tombstoned", "not_seen", "bogus"} {
		for _, rc := range receipts {
			for _, ep := range []string{epoch, "ffffffffffffffffffffffffffffffff"} {
				for _, g := range []any{3, 4.0} {
					seen := map[string]any{"state": st, "epoch": ep, "generation": g, "guest_receipt": rc}
					for _, tomb := range []map[string]any{nil, {"state": "tombstoned", "epoch": epoch, "generation": 3},
						{"state": "seen", "epoch": epoch, "generation": 3, "guest_receipt": rc}} {
						got := ctrlSettle(epoch, 3, seen, tomb)
						if got != settleOutcomeUnknown && got != settleServiceRestarting && got != settleStaleSession {
							t.Fatalf("%v %v -> %s", seen, tomb, got)
						}
						if st == "seen" && got == settleServiceRestarting {
							t.Fatalf("an intent that arrived settled ServiceRestarting: %v", seen)
						}
					}
				}
			}
		}
	}
	if ctrlSettle(epoch, 3, nil, nil) != settleOutcomeUnknown {
		t.Fatal("an unreachable device settled")
	}
}

// Property: drive the real log with random taps (published, aborted, lost) and core crashes; settle every pending
// intent through seen and tombstone. An intent that reached the device never settles ServiceRestarting (the core would
// answer "never sent" for input that may have been injected), and a ServiceRestarting intent can never arrive later.
func TestRecoverySettlementNeverClaimsNotSentForAnArrival(t *testing.T) {
	for seed := int64(1); seed <= 200; seed++ {
		rng := rand.New(rand.NewSource(seed))
		l := newRidLog()
		const gen = 1
		arrived := map[string]bool{}
		for i := range 30 {
			id := "intent-" + strconv.Itoa(i)
			if rng.Intn(3) > 0 { // the intent's tap reached the server before the crash
				if l.admit(gen, gen, id) == nil {
					arrived[id] = true
					switch rng.Intn(3) {
					case 0:
						l.finish(gen, id, map[string]any{"plan": i + 1, "injector": "done"})
					case 1:
						l.finish(gen, id, map[string]any{"plan": i + 1, "injector": "abort"})
					} // 2: the server was still waiting (in flight)
				}
			}
			seen, err := l.seen(gen, id)
			if err != nil {
				t.Fatal(err)
			}
			var tomb map[string]any
			if seen["state"] == "not_seen" && rng.Intn(3) > 0 { // else the tombstone's reply was lost
				if tomb, err = l.tombstone(gen, gen, id); err != nil {
					t.Fatal(err)
				}
			}
			got := ctrlSettle(l.epoch, gen, seen, tomb)
			if arrived[id] && got != settleOutcomeUnknown {
				t.Fatalf("seed %d: %s arrived and settled %s", seed, id, got)
			}
			if got == settleServiceRestarting {
				if err := l.admit(gen, gen, id); code(err) != "tombstoned" {
					t.Fatalf("seed %d: %s settled not-sent but could still arrive: %v", seed, id, err)
				}
			}
		}
	}
}
