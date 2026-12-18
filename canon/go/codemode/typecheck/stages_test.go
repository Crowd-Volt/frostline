package typecheck

import (
	"encoding/json"
	"testing"
	"time"
)

// A timed check says how long its folder and its classification took, and the broker's answer carries the stages only when
// the caller timed the check.
func TestATimedCheckNamesItsStages(t *testing.T) {
	stages := &Stages{}
	report := Check(WithStages(t.Context(), stages), &Request{Script: "d.look()", Lang: "js"}, &Surface{}, &fake{})
	if report.Verdict != Passed {
		t.Fatalf("%+v", report)
	}
	ms := stages.MS()
	for _, name := range []string{"folder", "classify"} {
		if _, ok := ms[name]; !ok {
			t.Errorf("no %s stage in %v", name, ms)
		}
	}
	report.Stages = ms
	answer, err := report.Broker("js")
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]map[string]float64
	if err = json.Unmarshal(answer, &decoded); err != nil || len(decoded["stages_ms"]) != len(ms) {
		t.Fatalf("the answer lost the stages: %s %v", answer, err)
	}
	report.Stages = nil
	if answer, _ = report.Broker("js"); string(answer) != `{"reply":{}}` {
		t.Errorf("an untimed check's answer: %s", answer)
	}
}

// Stages add up per name, keep the order they were first timed in, and a nil *Stages (an untimed check) times nothing.
func TestStagesAddUpAndNilTimesNothing(t *testing.T) {
	var none *Stages
	none.Since("pin", startedAgo(5e6))
	if none.MS() != nil || (&Stages{}).MS() != nil {
		t.Fatal("an untimed check has stages")
	}
	s := &Stages{}
	s.Since("pin", startedAgo(2e6))
	s.Since("pin", startedAgo(3e6))
	if got := s.MS()["pin"]; got < 5 || got > 50 {
		t.Errorf("pin = %v ms, want the two waits added (about 5)", got)
	}
	if StagesOf(t.Context()) != nil || StagesOf(WithStages(t.Context(), s)) != s {
		t.Error("the context does not carry the stages")
	}
}

func startedAgo(ns int64) time.Time { return time.Now().Add(-time.Duration(ns)) }
