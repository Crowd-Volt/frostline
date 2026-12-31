package main

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func planParams(rid string, epoch, generation any, awaitMS int, steps []byte) map[string]any {
	return map[string]any{"rid": rid, "epoch": epoch, "generation": generation, "await_ms": awaitMS,
		"steps": base64.StdEncoding.EncodeToString(steps)}
}

// callPlan sends one plan on the fixture's shared connection, framed at the plan method's own request limit.
func callPlan(t *testing.T, f *fixture, id int, params map[string]any) map[string]any {
	t.Helper()
	b, err := frame(map[string]any{"jsonrpc": "2.0", "id": id, "method": "plan", "params": params, "v": 2}, ctrlMaxPlanRequest)
	if err != nil {
		t.Fatal(err)
	}
	if f.conn == nil {
		f.conn = f.dial(t)
	}
	return rawCall(t, f.conn, b)
}

func TestAStretchedPlanSaysByHowMuchAndNothingElseIsBelieved(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	for i, c := range []struct{ said, want any }{{320, 320.0}, {nil, nil}, {0, nil}, {-5, nil}, {"320", nil}, {1e12, nil}} {
		n := i + 1
		value := map[string]any{"status": "done"}
		if c.said != nil {
			value["stretched_ms"] = c.said
		}
		answer(t, f.frames, fmt.Sprintf("frostline-input-plan-%d.bin", n), fmt.Sprintf("frostline-plan-result-%d.json", n), value)
		got := callPlan(t, f, n+1, planParams(fmt.Sprintf("late-%d", n), r["epoch"], r["generation"], 5000, step(2, 10, 20, 8)))
		if res, ok := got["result"].(map[string]any); !ok || res["injector"] != "done" || res["stretched_ms"] != c.want {
			t.Fatalf("%v: %v", c.said, got)
		}
	}
}

func TestATapOfAnOlderCallerIsTriedAgainOnlyWhenNothingOfItArrived(t *testing.T) {
	nothing := map[string]any{"status": "abort", "sent": 0}
	for name, c := range map[string]struct {
		said, then map[string]any
		again      bool
		result     bool
	}{
		"nothing sent":       {nothing, map[string]any{"status": "done"}, true, true},
		"nothing sent twice": {nothing, nothing, true, false},
		"finger down":        {map[string]any{"status": "abort", "sent": 1}, nil, false, false},
		"not said":           {map[string]any{"status": "abort"}, nil, false, false},
	} {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", c.said)
			if c.again {
				answer(t, f.frames, "frostline-input-plan-2.bin", "frostline-plan-result-2.json", c.then)
			}
			got := call(t, f.dial(t), 1, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0})
			if res, ok := got["result"].(map[string]any); ok != c.result || ok && res["injector"] != "done" {
				t.Fatal(got)
			}
			if e, ok := got["error"].(map[string]any); ok == c.result || ok && e["code"] != "outcome-unknown" {
				t.Fatal(got)
			}
			if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-2.bin")); (err == nil) != c.again {
				t.Fatalf("second plan: %v, want %v", err == nil, c.again)
			}
		})
	}
}

func TestATapThatWaitedForTheAppIsStillAnswered(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done", "stretched_ms": 320})
	got := callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "late", "epoch": r["epoch"], "generation": r["generation"]})
	if res, ok := got["result"].(map[string]any); !ok || res["injector"] != "done" || res["stretched_ms"] != 320.0 {
		t.Fatal(got)
	}
}

func TestAPlanIsPublishedOnceAndItsStepsReachTheMailbox(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	// 500 steps: larger than every other method's 4 KiB request
	var steps []byte
	for range 500 {
		steps = append(steps, step(2, 10, 20, 8)...)
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	got := callPlan(t, f, 2, planParams("swipe-1", r["epoch"], r["generation"], 5000, steps))
	if res, ok := got["result"].(map[string]any); !ok || res["injector"] != "done" || res["plan"] != 1.0 {
		t.Fatal(got)
	}
	plan, err := os.ReadFile(filepath.Join(f.frames, "frostline-input-plan-1.bin"))
	if err != nil || len(plan) != 16+len(steps) || binary.LittleEndian.Uint32(plan[12:]) != 500 || !bytes.Equal(plan[16:], steps) {
		t.Fatalf("plan file %d bytes, %v", len(plan), err)
	}
	again := callPlan(t, f, 3, planParams("swipe-1", r["epoch"], r["generation"], 5000, steps))
	if e, ok := again["error"].(map[string]any); !ok || e["code"] != "duplicate" {
		t.Fatal(again)
	}
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-2.bin")); err == nil {
		t.Fatal("a repeated request wrote a second plan")
	}
	// await_ms 0 (a frame-step take holds the clock): published, not waited for
	queued := callPlan(t, f, 4, planParams("key-1", r["epoch"], r["generation"], 0, step(5, 0, 0, 0)))
	if res, ok := queued["result"].(map[string]any); !ok || res["injector"] != "queued" || res["plan"] != 2.0 {
		t.Fatal(queued)
	}
	seen := callV2(t, f, 5, "seen", map[string]any{"rid": "key-1"})["result"].(map[string]any)
	if seen["state"] != "seen" || seen["guest_receipt"].(map[string]any)["injector"] != "queued" {
		t.Fatal(seen)
	}
}

func TestAPlanThatDoesNotEndDoneIsOutcomeUnknown(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	got := callPlan(t, f, 2, planParams("late", r["epoch"], r["generation"], 30, step(5, 0, 0, 0)))
	if e, ok := got["error"].(map[string]any); !ok || e["code"] != "outcome-unknown" {
		t.Fatal(got)
	}
}

func TestPlanParamsAreChecked(t *testing.T) {
	epoch := strings.Repeat("a", 32)
	good := planParams("r", epoch, 1, 0, step(5, 0, 0, 0))
	nan := step(1, 0, 0, 0)
	binary.LittleEndian.PutUint64(nan[8:], 0x7ff8000000000001)
	bad := map[string]map[string]any{
		"no steps":       planParams("r", epoch, 1, 0, nil),
		"part of a step": planParams("r", epoch, 1, 0, make([]byte, 31)),
		"sleep":          planParams("r", epoch, 1, 0, step(4, 0, 0, 0)),
		"appearance":     planParams("r", epoch, 1, 0, step(10, 0, 0, 0)),
		"not a number":   planParams("r", epoch, 1, 0, nan),
		"too many":       planParams("r", epoch, 1, 0, make([]byte, (ctrlMaxPlanSteps+1)*planStepSize)),
		"long wait":      planParams("r", epoch, 1, ctrlMaxAwaitMS+1, step(5, 0, 0, 0)),
		"no request id":  {"epoch": epoch, "generation": 1, "await_ms": 0, "steps": good["steps"]},
	}
	parse := func(params map[string]any, version int) error {
		b, err := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "plan", "params": params, "v": version}, 2*ctrlMaxPlanRequest)
		if err != nil {
			t.Fatal(err)
		}
		_, err = parseRequest(b[4:])
		return err
	}
	if err := parse(good, 2); err != nil {
		t.Fatal(err)
	}
	if parse(good, 1) == nil {
		t.Fatal("a version 1 plan was admitted")
	}
	for name, params := range bad {
		if parse(params, 2) == nil {
			t.Errorf("%s was admitted", name)
		}
	}
}

func TestOnlyAPlanMayPassTheSmallRequestLimit(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	body, err := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": map[string]any{},
		"pad": strings.Repeat("x", ctrlMaxRequest)}, ctrlMaxPlanRequest)
	if err != nil {
		t.Fatal(err)
	}
	if r := rawCall(t, c, body); r != nil {
		t.Fatalf("a large ping was answered: %v", r)
	}
}

// REVIEW-1764 S1: ping says the server takes "plan", so a core can refuse a swipe or key on a supervisor started before the
// update instead of sending a method it closes on. A version-1 caller (the Python client) is answered as before.
func TestPingAdvertisesThePlanMethod(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	if r["plan"] != 1.0 || r["facts"] != 1.0 || r["looks"] != 1.0 || len(r) != 7 {
		t.Fatal(r)
	}
}
