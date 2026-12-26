package inputverbs

// `swipe` and `key` take --expect-* as every action verb does: the call fails (exit 16, with a screenshot) unless it holds
// after the input. The judge is `frostline expect`'s own (service.Expecter), in two halves around the input:
//   - arm, before it: a mistyped condition is a usage error with nothing sent, and --expect-change and --expect-navigated
//     keep the screen from before;
//   - check, after it: it waits for the conditions and answers the failure with its evidence.
// The input is sent once, through the journal, whatever the check says.

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

func expectFlags() []string {
	return []string{"--expect-visible", "--expect-gone", "--expect-change", "--expect-contains", "--expect-timeout", "--step"}
}

// pending is an armed expectation, and the time scale its reply is written in.
type pending struct {
	expecting service.Expecting
	scale     int64
}

const heldExpect = "--expect reads the screen, and a frame-step take holds the device clock (the app cannot answer until it steps " +
	"on): check the take's frames instead"

// arm checks the conditions and keeps what the screen is before the input. A non-nil outcome ends the call with nothing sent.
func (v *Verbs) arm(ctx context.Context, request Request, want *service.Conditions, device *Device) (*service.Reply, error) {
	if device.Held != nil {
		return nil, refusal(nextstep.Frostline("frame", "resume"), "%s", heldExpect)
	}
	if v.judge == nil {
		return nil, errors.New("this service cannot judge --expect-*")
	}
	began := time.Now()
	expecting, refused := v.judge.Arm(ctx, request.Call, request.Start, want)
	request.Call.Stages.Add("expect_arm", time.Since(began))
	if refused == nil {
		*request.check = pending{expecting: expecting, scale: max(1, int64(device.Call.Snapshot.TimeScale))}
	}
	return refused, nil
}

// conclude judges the call's expectation after its input. A met one is written into the reply; anything else is the
// returned outcome, already answered, which says the input was sent.
func (v *Verbs) conclude(ctx context.Context, request Request, reply *Reply) *service.Reply {
	check := request.check
	if check.expecting == nil {
		return nil
	}
	footing := reply.Body.foot()
	done := &service.InputDone{}
	if footing.Time != nil {
		done.Durations = footing.Time.Durations
	}
	if watched := reply.Watched; watched != nil {
		done.Moving = watched.Animating // a region that keeps moving says nothing about navigation
		done.Activity = watched.activity
		if watched.Effect != nil {
			if raw, err := json.Marshal(watched.Effect); err == nil {
				done.Effect = raw
			}
		}
	}
	if tap, ok := reply.Body.(*labelReply); ok {
		done.TouchesOff = tap.TouchesOff
	}
	began := time.Now()
	found := check.expecting.Check(ctx, done)
	request.Call.Stages.Add("expect", time.Since(began))
	if found.Failed != nil {
		out := *found.Failed
		out.DeviceNS = int64(reply.DeviceNS)
		return &out
	}
	footing.restamp(request.Start, found.Times, check.scale)
	footing.Expect = found.Met
	return nil
}

// restamp adds the check's durations to the reply's time block and the check's wait to its ms.
func (f *footer) restamp(start time.Time, checked map[string]service.Duration, scale int64) {
	f.Millis = tenth(float64(time.Since(start)) / float64(time.Millisecond))
	if len(checked) != 0 {
		all := map[string]service.Duration{}
		if f.Time != nil {
			maps.Copy(all, f.Time.Durations)
		}
		maps.Copy(all, checked)
		f.Time = &Times{Base: "app", Scale: scale, Durations: all}
	}
	if scale > 1 {
		app := tenth(f.Millis / float64(scale))
		f.AppMS, f.TimeScale = &app, scale
	}
}

// metLine is the line a human reads for a met expectation.
func metLine(raw json.RawMessage) string {
	var met struct {
		Step string   `json:"step"`
		Met  []string `json:"met"`
	}
	if json.Unmarshal(raw, &met) != nil || len(met.Met) == 0 {
		return ""
	}
	return "  ✓ expect " + met.Step + ": " + strings.Join(met.Met, ", ")
}

// conditionsOf are a call's --expect-*, nil without a condition: --step, --expect-timeout and --expect-contains alone ask
// for nothing, as in Python.
func conditionsOf(visible, gone []string, change, contains *bool, timeout *schema.NumberOrText,
	step *string) *service.Conditions {
	want := &service.Conditions{Visible: visible, Gone: gone, Change: set(change),
		Contains: set(contains), Timeout: timeout, Step: step}
	if !want.Asked() {
		return nil
	}
	return want
}
