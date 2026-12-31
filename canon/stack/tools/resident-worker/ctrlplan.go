package main

// The "plan" method (CTRL-SPEC.md): one input plan of keyboard or touch steps, published at most once under the same
// request-ID log as a version-2 tap. The core's Go `swipe` and `key` send it.

import (
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"math"
	"time"
)

const (
	ctrlMaxPlanSteps = 8192
	planStepSize     = 32
	// ctrlMaxPlanRequest holds a plan's base64 and its envelope; every other method keeps ctrlMaxRequest.
	ctrlMaxPlanRequest = ctrlMaxPlanSteps*planStepSize*4/3 + ctrlMaxRequest
	ctrlMaxAwaitMS     = 3_600_000
	// ctrlMaxStepCoord bounds a step's point: a swipe may end off the screen, never at an absurd place.
	ctrlMaxStepCoord = 1 << 20
)

// planBytes decodes a plan's steps: whole 32-byte steps of a known kind with finite points, or nil.
func planBytes(raw json.RawMessage) []byte {
	text, ok := isString(raw)
	if !ok {
		return nil
	}
	steps, err := base64.StdEncoding.Strict().DecodeString(text)
	if err != nil || len(steps) == 0 || len(steps)%planStepSize != 0 || len(steps) > ctrlMaxPlanSteps*planStepSize {
		return nil
	}
	for at := 0; at < len(steps); at += planStepSize {
		kind := binary.LittleEndian.Uint32(steps[at:])
		// down, move, up, key down, key up, touch frame, finger (frostline_core.STEP_*); no sleep, orientation or appearance
		if kind == 0 || kind == 4 || kind > 8 {
			return nil
		}
		for _, off := range []int{8, 16} {
			v := math.Float64frombits(binary.LittleEndian.Uint64(steps[at+off:]))
			if math.IsNaN(v) || math.Abs(v) > ctrlMaxStepCoord {
				return nil
			}
		}
	}
	return steps
}

func validPlanParams(version int, p map[string]json.RawMessage) bool {
	rid, ok1 := isString(p["rid"])
	epoch, ok2 := isString(p["epoch"])
	_, gen := isInt(p["generation"], 1, 1<<31-1)
	_, await := isInt(p["await_ms"], 0, ctrlMaxAwaitMS)
	return version >= 2 && keys(p, "rid", "epoch", "generation", "await_ms", "steps") && ok1 && validRID(rid) && ok2 &&
		validEpoch(epoch) && gen && await && planBytes(p["steps"]) != nil
}

// callBudget is one call's deadline from its arrival: a plan also gets the time its caller asks to wait for the injector.
func callBudget(req *ctrlRequest) time.Duration {
	if req.Method != "plan" {
		return ctrlCallBudget
	}
	await, _ := isInt(req.Params["await_ms"], 0, ctrlMaxAwaitMS)
	return ctrlCallBudget + time.Duration(await)*time.Millisecond
}

// notTaken is what a plan's sender is told for the injector's words for "nothing was sent" (iohid_touch_injector.m).
var notTaken = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"no-window":   "nothing took the input: the window it was for is not on the screen (frostline look shows what is there)",
	"finger-down": "nothing took the input: a UI test holds its finger on the screen, and a phone has one finger here (try again)",
}

// notDone is what the sender of plan n hears when the injector's last word on it is another than "done": an input that nobody took, or
// of which the app has a part, is never a result.
func notDone(n int64, status string) error {
	switch {
	case status == "done":
		return nil
	case notTaken[status] != "": // the device's word, so still no proof that nothing was sent (H3)
		return cfail("outcome-unknown", notTaken[status], map[string]any{"plan": n, "guest_status": status, "not_taken": true})
	}
	return outcomeUnknown(cfail("device-failed", "the injector did not report the plan done", nil), n, status)
}

// logged publishes steps for the request ID of p, at most once: the ID enters the log before its plan can be written. With
// awaitFor 0 it returns as soon as the plan is published ("queued": a frame-step take holds the device clock and runs it at
// its next step); otherwise it waits for the injector's "done".
func (d *ctrlDevice) logged(cur map[string]any, fr string, gen int, p map[string]json.RawMessage, steps []byte,
	awaitFor time.Duration, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	rid, _ := isString(p["rid"])
	want, err := d.fence(p)
	if err != nil {
		return nil, err
	}
	if err := d.log.admit(gen, want, rid); err != nil {
		return nil, err
	}
	var receipt map[string]any
	defer func() { d.log.finish(gen, rid, receipt) }() // also on a panic or an early return: seen, no receipt
	if tapAdmitHook != nil {
		tapAdmitHook()
	}
	// the refs expire only once every check before publication passed (REVIEW-1422 L1, VERIFY-1422 L1)
	expire := func() error { return expireRows(cur) }
	if awaitFor == 0 {
		n, err := d.publishPlan(cur, fr, steps, deadline, cancelled, expire)
		if n > 0 {
			receipt = map[string]any{"plan": int(n), "injector": "queued"}
		}
		switch {
		case err != nil && n > 0:
			return nil, outcomeUnknown(err, n, "")
		case err != nil:
			return nil, err
		}
		return map[string]any{"plan": int(n), "injector": "queued"}, nil
	}
	// REVIEW-1422 H3: never a second plan for one ID (the injector cannot prove nothing was sent)
	n, status, late, sent, err := d.sendPlan(cur, fr, steps, 1, awaitFor, deadline, cancelled, expire)
	if sent {
		receipt = map[string]any{"plan": int(n), "injector": status} // guest-written: evidence only
		if status == "" {
			receipt = nil
		}
	}
	switch {
	case err != nil && sent:
		return nil, outcomeUnknown(err, n, status)
	case err != nil:
		return nil, err
	}
	if err := notDone(n, status); err != nil {
		return nil, err
	}
	reply := map[string]any{"plan": int(n), "injector": status}
	if late > 0 { // the app read late, and the gesture waited for it
		reply["stretched_ms"] = late
	}
	return reply, nil
}
