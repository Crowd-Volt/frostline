package inputverbs_test

// REVIEW-1764 B1: `swipe` and `key` keep --expect-* and --step. The judge is armed before the input (a mistyped condition
// sends nothing, and --expect-change / --expect-navigated need the screen from before) and checks after it. The input is
// sent exactly once whatever the check says. What the judge itself answers is tested with it, in service/verbs/observe.

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
	inputverbs "frostline/service/verbs/input"
)

// judge records what it is asked, and how many plans had been sent each time.
type judge struct {
	plans   func() int
	refuse  *service.Outcome // the arm's answer, when set
	unmet   *service.Outcome // the check's answer, when set
	wanted  []service.Conditions
	done    []service.InputDone
	armedAt []int
	checked []int
}

func (j *judge) Arm(_ context.Context, _ *service.Call, _ time.Time, want *service.Conditions) (service.Expecting, *service.Outcome) {
	j.wanted, j.armedAt = append(j.wanted, *want), append(j.armedAt, j.plans())
	if j.refuse != nil {
		return nil, j.refuse
	}
	return j, nil
}

func (j *judge) Check(_ context.Context, done *service.InputDone) service.Expected {
	j.done, j.checked = append(j.done, *done), append(j.checked, j.plans())
	if j.unmet != nil {
		return service.Expected{Failed: j.unmet}
	}
	return service.Expected{Met: json.RawMessage(`{"met":["visible 'Results'"],"step":"s","waited_app_ms":4,"waited_wall_ms":4}`),
		Times: map[string]service.Duration{"expect_timeout": {Given: "3", AppMS: 3000, WallMS: 3000}}}
}

func TestAnExpectationRunsAroundTheInputWhichIsSentOnce(t *testing.T) {
	for _, argv := range [][]string{
		{"key", "return", "--expect-visible", "Results", "--expect-timeout", "3", "--step", "s"},
		{"key", "--expect-navigated", "return"},
		{"swipe", "200", "700", "200", "300", "--expect-change"},
		{"swipe", "200", "700", "200", "300", "--hold", "1s", "--expect-gone", "Spinner", "--expect-contains"},
		{"swipe", "200", "700", "200", "300", "--expect-pixel", "1,2=ff0000", "--no-wait"},
		{"key", "--up", "all", "--expect-visible", "Results"}, // nothing held: no input, and the check still runs
	} {
		b := newBox(t)
		got := b.run("r", argv...)
		sends := 1
		if argv[1] == "--up" {
			sends = 0
		}
		j := b.judge
		if got.outcome.Code != 0 || len(b.sent) != sends || len(j.armedAt) != 1 || len(j.checked) != 1 {
			t.Fatalf("%v: plans %d, judge %+v, outcome %+v %s", argv, len(b.sent), j, got.outcome, got.raw)
		}
		if j.armedAt[0] != 0 || j.checked[0] != sends {
			t.Fatalf("%v: the check is not around the input: armed after %d, checked after %d", argv, j.armedAt[0], j.checked[0])
		}
		has(t, got, `"expect":{"met":["visible 'Results'"],"step":"s","waited_app_ms":4,"waited_wall_ms":4},"cmd":"`+argv[0]+`"`)
		has(t, got, `"expect_timeout":{"given":"3","app_ms":3000,"wall_ms":3000}`)
		var result map[string]json.RawMessage
		if err := json.Unmarshal(got.outcome.Result, &result); err != nil || result["expect"] == nil {
			t.Fatalf("%v: result %s", argv, got.outcome.Result)
		}
		// What the judge needs for a failure's object: the input's own time echo and effect.
		if waits := !strings.Contains(strings.Join(argv, " "), "--no-wait") && sends == 1; waits &&
			(j.done[0].Effect == nil || j.done[0].Durations["settle_timeout"].AppMS == 0) {
			t.Fatalf("%v: the check was not told what the input did: %+v", argv, j.done[0])
		}
	}
}

func TestTheConditionsReachTheJudgeAsTheCallerWroteThem(t *testing.T) {
	b := newBox(t)
	b.run("r", "key", "return", "--expect-visible", "A", "--expect-visible=-B", "--expect-gone", "C", "--expect-pixel",
		"1,2=ff0000", "--expect-change", "--expect-navigated", "--expect-contains", "--expect-timeout", "wall:9", "--step", "my step")
	if len(b.judge.wanted) != 1 {
		t.Fatalf("%+v", b.judge)
	}
	want := b.judge.wanted[0]
	if strings.Join(want.Visible, ",") != "A,-B" || strings.Join(want.Gone, ",") != "C" || strings.Join(want.Pixel, ";") != "1,2=ff0000" ||
		!want.Change || !want.Navigated || !want.Contains || want.Timeout == nil || *want.Timeout.Text != "wall:9" || *want.Step != "my step" {
		t.Fatalf("%+v", want)
	}
}

func TestAnUnmetExpectationIsTheCallsOutcomeAfterOneInput(t *testing.T) {
	b := newBox(t)
	b.judge.unmet = &service.Outcome{Code: 16, Started: true, Err: &wire.Error{Code: wire.CodeDeviceFailure, Effect: wire.EffectApplied}}
	got := b.run("r", "key", "return", "--expect-visible", "Nope")
	if got.outcome.Code != 16 || len(b.sent) != 1 || !got.outcome.Started || got.outcome.Err == nil || got.outcome.Err.Effect != wire.EffectApplied {
		t.Fatalf("plans %d, outcome %+v %+v %s", len(b.sent), got.outcome, got.outcome.Err, got.raw)
	}
}

func TestAConditionTheJudgeRefusesSendsNothing(t *testing.T) {
	b := newBox(t)
	b.judge.refuse = &service.Outcome{Code: 2, Err: &wire.Error{Code: wire.CodeUsage, Effect: wire.EffectNone}}
	got := b.run("r", "swipe", "200", "700", "200", "300", "--expect-pixel", "999,1=ff0000")
	if got.outcome.Code != 2 || len(b.sent) != 0 || len(b.judge.checked) != 0 || got.outcome.Started {
		t.Fatalf("plans %d, outcome %+v %+v %s", len(b.sent), got.outcome, got.outcome.Err, got.raw)
	}
}

func TestAnInputThatFailedIsNotChecked(t *testing.T) {
	b := newBox(t)
	got := b.run("r", "key", "return", "--strict", "--expect-visible", "A")
	if got.outcome.Code != 18 || len(b.judge.armedAt) != 1 || len(b.judge.checked) != 0 || len(b.sent) != 1 {
		t.Fatalf("judge %+v, %+v", b.judge, got.outcome)
	}
}

func TestExpectationOptionsWithoutAConditionAreIgnoredAsPythonDoes(t *testing.T) {
	b := newBox(t)
	got := b.run("r", "key", "return", "--step", "s", "--expect-timeout", "3", "--expect-contains")
	if got.outcome.Code != 0 || len(b.judge.armedAt) != 0 || len(b.sent) != 1 {
		t.Fatalf("judge %+v, %+v %s", b.judge, got.outcome, got.raw)
	}
}

func TestAnExpectationUnderAHeldClockIsRefusedWithNothingSent(t *testing.T) {
	b := newBox(t)
	b.held = &inputverbs.HeldClock{ID: "take-1", State: "paused", Step: json.RawMessage("3")}
	got := b.run("r", "key", "return", "--expect-visible", "A")
	if got.outcome.Code != 2 || len(b.sent) != 0 || len(b.judge.armedAt) != 0 || !strings.Contains(got.raw, "--expect reads the screen") {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
}

// REVIEW-1764 S1: a device started before the update is refused with nothing sent, and told how to get past it.
func TestADeviceStartedBeforeTheUpdateIsRefusedWithNothingSent(t *testing.T) {
	for _, argv := range [][]string{{"key", "return"}, {"swipe", "200", "700", "200", "300", "--expect-visible", "A"}} {
		b := newBox(t)
		b.outdated = true
		got := b.run("r", argv...)
		if got.outcome.Code != 2 || got.outcome.Started || len(b.sent) != 0 || len(b.judge.armedAt) != 0 ||
			string(got.outcome.Err.Effect) != "none" {
			t.Fatalf("%v: plans %d, judge %+v, %+v %+v", argv, len(b.sent), b.judge, got.outcome, got.outcome.Err)
		}
		// MEASURED on lab 4: `relaunch` keeps the supervisor, so only down and up get past this.
		has(t, got, `"next":"frostline down   (then frostline up APP; relaunch keeps the old supervisor)"`)
		has(t, got, "started before this update")
		has(t, got, "stop it and start it again")
	}
}
