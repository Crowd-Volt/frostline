package lifecycle_test

import (
	"errors"
	"slices"
	"strings"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/lifecycle"
	"frostline/domain/machine"
	"frostline/domain/model"
)

// Every (phase, event) pair, against the rows written out here: what is not listed is refused by Transition.
func TestEveryPhaseEventPair(t *testing.T) {
	want := map[string]string{
		"unclaimed Claim": "claimed",
		"claimed Start":   "booting", "claimed Stop": "stopping", "claimed Fault": "failed", "claimed Reset": "resetting", "claimed Exited": "ended",
		"booting BecameReady": "ready", "booting Stop": "stopping", "booting Fault": "failed", "booting Reset": "resetting", "booting Exited": "ended",
		"ready Relaunch": "booting", "ready Stop": "stopping", "ready Fault": "failed", "ready Reset": "resetting", "ready Exited": "ended",
		"stopping FinishedCleanup": "ended", "stopping Fault": "failed", "stopping Reset": "resetting", "stopping Exited": "ended",
		"failed BeginCleanup": "cleaning", "failed Reset": "resetting",
		"cleaning FinishedCleanup": "cleaned", "cleaning Reset": "resetting",
		"resetting FinishedCleanup": "ended", "resetting Start": "booting", "resetting Fault": "failed", "resetting Exited": "ended",
	}
	id := lifecycle.SessionEvent{Session: domaintest.Session(), AppEpoch: 2}
	all := []lifecycle.Event{lifecycle.Claim{Owner: "next", TimeScale: 8}, lifecycle.Start(id), lifecycle.Relaunch(id),
		lifecycle.BecameReady(id), lifecycle.Stop(id), lifecycle.Fault(id), lifecycle.BeginCleanup(id),
		lifecycle.FinishedCleanup(id), lifecycle.Reset(id), lifecycle.Exited(id)}
	base := domaintest.Snapshot()
	slots := []model.Slot{model.Vacant{DeviceID: "d1", Revision: base.Revision, Generation: base.Session.Generation}}
	for _, phase := range model.SessionPhases() {
		s := base
		s.Phase = phase
		slots = append(slots, s)
	}
	checked := 0
	for _, slot := range slots {
		for _, event := range all {
			pair := lifecycle.PhaseOfSlot(slot).String() + " " + lifecycle.KindOf(event).String()
			after, _, err := lifecycle.Transition(slot, event)
			target, legal := want[pair]
			var illegal *machine.IllegalTransition
			switch {
			case !legal && !errors.As(err, &illegal):
				t.Errorf("%s: want IllegalTransition, got %v", pair, err)
			case legal && (err != nil || after.Phase.String() != target):
				t.Errorf("%s: got %s, %v; want %s", pair, after.Phase, err, target)
			}
			checked++
		}
	}
	if checked != 100 || len(want) != len(lifecycle.Table().Rows()) {
		t.Fatalf("checked %d pairs, %d expected rows against %d table rows", checked, len(want), len(lifecycle.Table().Rows()))
	}
}

// legalChanges is every state change a session record may make; all other pairs are refused.
func legalChanges() map[string][]string {
	return map[string][]string{
		"booting":        {"launching", "launch-pending", "first-ui", "ready", "standby", "stopping", "failing", "failed", "ended"},
		"launching":      {"first-ui", "ready", "standby", "stopping", "failing", "failed", "ended"},
		"launch-pending": {"launching", "first-ui", "ready", "standby", "stopping", "failing", "failed", "ended"},
		"first-ui":       {"ready", "standby", "stopping", "failing", "failed", "ended"},
		"relaunching":    {"ready", "stopping", "failing", "failed", "ended"},
		"ready":          {"relaunching", "stopping", "failing", "failed", "ended"},
		"standby":        {"launching", "stopping", "failing", "failed", "ended"},
		"stopping":       {"failing", "failed", "ended"},
		"failing":        {"stopping", "failed", "ended"},
		"failed":         nil,
		"ended":          nil,
	}
}

func TestEverySessionStateChange(t *testing.T) {
	legal := legalChanges()
	states := lifecycle.DocStates()
	if len(states) != len(legal) {
		t.Fatalf("%d states, %d rows", len(states), len(legal))
	}
	for _, from := range states {
		for _, to := range append(states, "building", "") {
			for _, supervised := range []bool{false, true} {
				facts := &lifecycle.LegacyFacts{Device: "d1", State: from, HasSupervisor: supervised, Revision: 1}
				before, ok, err := lifecycle.SnapshotOf(facts)
				if !ok || err != nil {
					t.Fatalf("%s has no phase: %v", from, err)
				}
				after, err := lifecycle.Follow(facts, to)
				if from != to && !slices.Contains(legal[from], to) {
					var refused *lifecycle.TransitionError
					var table *machine.IllegalTransition
					if !errors.As(err, &refused) || !errors.As(err, &table) || refused.From != from || refused.To != to {
						t.Errorf("%s -> %q (supervised %v): want a refusal, got %v", from, to, supervised, err)
					}
					continue
				}
				if err != nil {
					t.Errorf("%s -> %s (supervised %v): %v", from, to, supervised, err)
					continue
				}
				want, ok, err := lifecycle.SnapshotOf(&lifecycle.LegacyFacts{Device: "d1", State: to, HasSupervisor: true})
				if !ok || err != nil {
					t.Fatalf("%s has no phase: %v", to, err)
				}
				// A relabel of an unsupervised record keeps it claimed; every real change lands in the target's phase.
				if after.Phase != want.Phase && after.Phase != before.Phase {
					t.Errorf("%s -> %s (supervised %v): phase %s, want %s", from, to, supervised, after.Phase, want.Phase)
				}
				if after.Phase == before.Phase && before.Phase != model.PhaseClaimed && before.Phase != want.Phase {
					t.Errorf("%s -> %s: phase stayed %s", from, to, after.Phase)
				}
			}
		}
	}
}

func TestEndedAndFailedAreFrozen(t *testing.T) {
	for _, from := range []string{"ended", "failed"} {
		_, err := lifecycle.Follow(&lifecycle.LegacyFacts{Device: "d1", State: from, HasSupervisor: true}, "ready")
		if err == nil || !strings.Contains(err.Error(), "illegal session transition: "+from+" -> ready") {
			t.Fatalf("%s -> ready: %v", from, err)
		}
	}
	if _, err := lifecycle.Follow(&lifecycle.LegacyFacts{Device: "d1", State: "building"}, "ready"); err == nil {
		t.Fatal("a record with an unknown state changed")
	}
}

func TestReplaceNeedsTheOldSessionToBeOver(t *testing.T) {
	for _, from := range append(lifecycle.DocStates(), "") {
		for _, gone := range []bool{false, true} {
			var facts *lifecycle.LegacyFacts
			if from != "" {
				facts = &lifecycle.LegacyFacts{Device: "d1", State: from, HasSupervisor: true}
			}
			err := lifecycle.Replace(facts, gone, "booting")
			over := from == "" || from == "ended" || from == "failed" || gone
			if (err == nil) != over {
				t.Errorf("replace %q (gone %v): %v", from, gone, err)
			}
		}
	}
	for _, to := range lifecycle.DocStates() {
		if err := lifecycle.Replace(nil, false, to); (err == nil) != (to == "booting" || to == "launching") {
			t.Errorf("a new session in %s: %v", to, err)
		}
	}
}
