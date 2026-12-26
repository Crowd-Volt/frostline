package rn

import (
	"cmp"
	"context"
	"fmt"
	"maps"
	"math"
	"time"

	"frostline/domain/nextstep"
	"frostline/internal/sampler"
)

// A phone that cannot start now because another one runs: `rn up --queue SECONDS` waits here for its turn, before it starts Metro's prewarm and
// the forwards (an armed forward gives up after two minutes without its device), and without --queue the refusal says who has the machine.

const (
	queueMost  = 1800 // the longest `up --queue S`
	queueUsual = 600  // where nobody knows when the other phone ends
	// queueIn is how long the launch itself stands in the box's line: long enough for an up that came between, and well within an armed
	// forward's time.
	queueIn = 45 * time.Second
)

// waitsFor is the field of a refusal that says what the launch waits for in line, there when --queue helps.
const waitsFor = "waits_for"

// lineLook is how often a waiting `rn up` asks whether the machine is free. A variable so a test can lower it.
var lineLook = 2 * time.Second

// heldError is the refusal of an `rn up` whose phone cannot start now.
type heldError struct {
	fields map[string]any // of the answer
	why    string
}

func (e *heldError) Error() string { return e.why }

// phoneHeld says why the phone cannot start now, nil when nothing the status knows keeps it: state is the box's `status`.
func phoneHeld(state map[string]any) *heldError {
	rows, _ := state["holders"].([]any)
	why := text(state, "why_busy")
	if !inUse(state) {
		if len(rows) == 0 {
			return nil
		}
		return &heldError{why: cmp.Or(why, "another phone holds the machine")}
	}
	if why != "" {
		why = ": " + why
	}
	return &heldError{why: errDeviceUp.msg + why}
}

// refusal is phoneHeld's answer to this `rn up`. Its next step is the same command: in line, or on a phone of its own beside the ones that run.
// It ends no phone; the calling agent's own is its own to end.
func (e *Env) refusal(o *Options, state map[string]any) *heldError {
	held := phoneHeld(state)
	if held == nil {
		return nil
	}
	rows, _ := state["holders"].([]any)
	line := *o
	line.Queue = inLineFor(state, rows)
	waits := nextstep.Frostline(upWords(&line, o.Port)...)
	beside := func(device string) nextstep.Step { // this `rn up` on a phone of its own; the other way on is the line
		return nextstep.Frostline(append([]string{"--device", device}, upWords(o, o.Port)...)...).Or(waits)
	}
	answer := map[string]any{"error": "busy", waitsFor: "machine"}
	named := false // the ones that run have names
	if len(rows) > 0 {
		answer["holders"] = rows
		first, _ := rows[0].(map[string]any)
		named = first["device"] != nil || first["private"] == true
	}
	mine, _ := state["mine"].(bool)
	switch {
	case inUse(state) && mine:
		answer["next"] = nextstep.Frostline("down").Or(nextstep.Frostline(upWords(o, o.Port)...)).
			Hint("that phone is yours: end it when you need it no more, then the other command starts this app")
	case e.Device == "" && named: // and this one has none
		answer["next"] = beside("second").Hint("this starts on a phone with a name, beside them")
	case inUse(state) && e.Device != "":
		answer["next"] = beside(e.Device + "-2").Hint("this starts on a phone of its own, beside that one")
	default:
		answer["next"] = waits.Hint("it waits in line and starts by itself; give the command that long, or run it in the background")
	}
	held.fields = answer
	return held
}

// inLineFor is how long to wait for the phones that status names, in whole minutes: until the last of them ends by itself.
func inLineFor(state map[string]any, rows []any) int {
	left, _ := state["remaining_s"].(float64)
	if !inUse(state) {
		left = 0
	}
	now := float64(time.Now().Unix())
	for _, row := range rows {
		if holder, _ := row.(map[string]any); holder != nil {
			if until, known := holder["until"].(float64); known {
				left = max(left, until-now)
			}
		}
	}
	if left <= 0 {
		return queueUsual
	}
	return min(queueMost, max(queueUsual, 60*(1+int(math.Ceil(left/60)))))
}

// awaitTurn is `rn up --queue`: it waits until this device's `up` would be let in, at most until end, and says once for whom. When the time is up
// the launch goes on and is refused with who has the machine.
func (e *Env) awaitTurn(ctx context.Context, end time.Time) {
	ctx, over := context.WithDeadline(ctx, end)
	defer over()
	said := ""
	_ = sampler.Until(ctx, sampler.Retry, lineLook, func(ctx context.Context) (bool, error) {
		state, err := e.CLI.JSON(ctx, []string{"status"}, 30*time.Second)
		if free, known := state["free"].(bool); err != nil || !known || free {
			return true, err // free, or a box that cannot say: the launch finds out
		}
		if why := cmp.Or(text(state, "why_busy"), "another phone runs"); why != said {
			said = why
			_, _ = fmt.Fprintf(e.IO.Stderr, "frostline rn up: waits in line, at most until %s: %s\n", end.Local().Format("15:04"), why)
		}
		return false, nil
	}) // the launch says how it stands when the time is up
}

// startInTurn starts the session when the machine has room, waiting for that as long as --queue says: a launch that another one overtook waits
// again.
func (e *Env) startInTurn(ctx context.Context, o *Options, start func(*Options) (map[string]any, int)) (result map[string]any, code int) {
	if o.Queue == 0 {
		return start(o)
	}
	began := time.Now()
	end := began.Add(time.Duration(o.Queue) * time.Second)
	for {
		e.awaitTurn(ctx, end)
		waited := time.Since(began)
		now := *o
		now.Queue = int(min(queueIn, max(time.Second, time.Until(end))) / time.Second)
		if result, code = start(&now); text(result, waitsFor) == "" && text(result, "reason") != "slots" {
			if ok(result) && waited > lineLook {
				result["waited_in_line_s"] = int(waited.Round(time.Second) / time.Second)
			}
			return result, code
		}
		if ctx.Err() != nil || !time.Now().Before(end) {
			result["message"] = fmt.Sprintf("%s. It waited %d s in line", text(result, "message"), int(time.Since(began).Round(time.Second)/time.Second))
			return result, code
		}
	}
}

// inLineAgain makes the box's own refusal of the launch's `up` one of this `rn up`: the command to type is this one.
func (e *Env) inLineAgain(o *Options, result map[string]any) {
	if text(result, waitsFor) == "" {
		return
	}
	if held := e.refusal(o, map[string]any{"holders": result["holders"], "why_busy": text(result, "message")}); held != nil {
		maps.Copy(result, held.fields) // its next step takes the place of the box's (settle)
	}
}
