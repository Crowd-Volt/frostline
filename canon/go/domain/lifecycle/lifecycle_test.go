package lifecycle_test

import (
	"errors"
	"reflect"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/lifecycle"
	"frostline/domain/machine"
	"frostline/domain/model"
)

// Ports test_lifecycle_matrix and test_lifecycle_claims_are_isolated_from_prior_generations.

func events() []lifecycle.Event {
	id := lifecycle.SessionEvent{Session: domaintest.Session(), AppEpoch: 2}
	return []lifecycle.Event{
		lifecycle.Claim{Owner: "next", TimeScale: 8},
		lifecycle.Start(id), lifecycle.Relaunch(id), lifecycle.BecameReady(id), lifecycle.Stop(id),
		lifecycle.Fault(id), lifecycle.BeginCleanup(id), lifecycle.FinishedCleanup(id),
	}
}

func effectOf(kind lifecycle.EventKind) (lifecycle.EffectKind, bool) {
	switch kind {
	case lifecycle.KindStart:
		return lifecycle.StartProcess, true
	case lifecycle.KindRelaunch:
		return lifecycle.RelaunchProcess, true
	case lifecycle.KindStop:
		return lifecycle.StopAndClean, true
	case lifecycle.KindBeginCleanup:
		return lifecycle.CleanResources, true
	case lifecycle.KindClaim, lifecycle.KindBecameReady, lifecycle.KindFault, lifecycle.KindFinishedCleanup,
		lifecycle.KindReset, lifecycle.KindExited:
	}
	return 0, false
}

func TestLifecycleMatrix(t *testing.T) {
	if err := lifecycle.Table().Err(); err != nil {
		t.Fatal(err)
	}
	rows := map[[2]string]lifecycle.Phase{}
	for _, r := range lifecycle.Table().Rows() {
		rows[[2]string{r.From.String(), r.On.String()}] = r.To
	}
	snapshot := domaintest.Snapshot()
	slots := []model.Slot{model.Vacant{DeviceID: "d1", Revision: snapshot.Revision, Generation: snapshot.Session.Generation}}
	for _, phase := range model.SessionPhases() {
		s := snapshot
		s.Phase = phase
		slots = append(slots, s)
	}
	for _, slot := range slots {
		phase := lifecycle.PhaseOfSlot(slot)
		for _, event := range events() {
			kind := lifecycle.KindOf(event)
			target, allowed := rows[[2]string{phase.String(), kind.String()}]
			after, emitted, err := lifecycle.Transition(slot, event)
			if !allowed {
				var illegal *machine.IllegalTransition
				if !errors.As(err, &illegal) {
					t.Errorf("%s on %s: want IllegalTransition, got %v", kind, phase, err)
				}
				continue
			}
			if err != nil {
				t.Fatalf("%s on %s: %v", kind, phase, err)
			}
			if lifecycle.PhaseOf(after.Phase) != target {
				t.Errorf("%s on %s: phase %s, want %s", kind, phase, after.Phase, target)
			}
			revision := snapshot.Revision
			if after.Revision != revision+1 {
				t.Errorf("%s on %s: revision %d", kind, phase, after.Revision)
			}
			epoch := model.AppEpoch(2)
			switch kind {
			case lifecycle.KindClaim:
				epoch = 0
			case lifecycle.KindStart, lifecycle.KindRelaunch:
				epoch = 3
			case lifecycle.KindBecameReady, lifecycle.KindStop, lifecycle.KindFault, lifecycle.KindBeginCleanup,
				lifecycle.KindFinishedCleanup, lifecycle.KindReset, lifecycle.KindExited:
			}
			if after.AppEpoch != epoch {
				t.Errorf("%s on %s: epoch %d, want %d", kind, phase, after.AppEpoch, epoch)
			}
			var want []lifecycle.Effect
			if effect, ok := effectOf(kind); ok {
				want = []lifecycle.Effect{{Kind: effect, Session: domaintest.Session(), AppEpoch: epoch}}
			}
			if !reflect.DeepEqual(emitted, want) {
				t.Errorf("%s on %s: effects %v, want %v", kind, phase, emitted, want)
			}
			generation := domaintest.Session().Generation
			if kind == lifecycle.KindClaim {
				generation++
			}
			if after.Session.Generation != generation {
				t.Errorf("%s on %s: generation %d", kind, phase, after.Session.Generation)
			}
		}
	}
}

// TestLifecycleClaimsAreIsolatedFromPriorGenerations is the generation isolation property: an event for another
// device, generation or epoch never changes a session, effects always name the current generation and epoch, a
// claim always allocates the next generation, and a failed generation cannot be reclaimed before cleanup.
func TestLifecycleClaimsAreIsolatedFromPriorGenerations(t *testing.T) {
	rng := domaintest.Rand(835)
	kinds := []func(lifecycle.SessionEvent) lifecycle.Event{
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.Start(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.Relaunch(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.BecameReady(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.Stop(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.Fault(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.BeginCleanup(e) },
		func(e lifecycle.SessionEvent) lifecycle.Event { return lifecycle.FinishedCleanup(e) },
	}
	for range 64 {
		start, _, err := lifecycle.Transition(model.Vacant{DeviceID: "d1"}, lifecycle.Claim{Owner: "owner", TimeScale: 8})
		if err != nil {
			t.Fatal(err)
		}
		for range 64 {
			if start.Phase.Terminal() {
				vacant, err := lifecycle.VacantAfter(&start)
				if err != nil {
					t.Fatal(err)
				}
				after, _, err := lifecycle.Transition(vacant, lifecycle.Claim{Owner: "next", TimeScale: 1})
				if err != nil || after.Session.Generation != start.Session.Generation+1 {
					t.Fatalf("reclaim: %+v, %v", after, err)
				}
				start = after
			}
			id := lifecycle.SessionEvent{
				Session: model.SessionKey{
					DeviceID:   []model.DeviceID{"d1", "d1", "d2"}[rng.IntN(3)],
					Generation: start.Session.Generation + []model.Generation{-1, 0, 0, 1}[rng.IntN(4)],
				},
				AppEpoch: start.AppEpoch + []model.AppEpoch{0, 0, 1}[rng.IntN(3)],
			}
			event := kinds[rng.IntN(len(kinds))](id)
			after, effects, err := lifecycle.Transition(start, event)
			var illegal *machine.IllegalTransition
			if errors.As(err, &illegal) {
				continue
			}
			if err != nil {
				t.Fatal(err)
			}
			if id.Session != start.Session || id.AppEpoch != start.AppEpoch {
				t.Fatalf("%T for %+v changed session %+v", event, id, start)
			}
			if after.Session != start.Session || after.Revision <= start.Revision {
				t.Fatalf("after %+v from %+v", after, start)
			}
			for _, e := range effects {
				if e.Session != after.Session || e.AppEpoch != after.AppEpoch {
					t.Fatalf("effect %+v outside %+v", e, after)
				}
			}
			switch event.(type) {
			case lifecycle.Start, lifecycle.Relaunch:
				if after.AppEpoch != start.AppEpoch+1 {
					t.Fatalf("epoch %d after %T", after.AppEpoch, event)
				}
			case lifecycle.Claim, lifecycle.BecameReady, lifecycle.Stop, lifecycle.Fault, lifecycle.BeginCleanup,
				lifecycle.FinishedCleanup:
			}
			if after.Phase == model.PhaseFailed {
				if _, err := lifecycle.VacantAfter(&after); !errors.As(err, &illegal) {
					t.Fatalf("failed generation reclaimed before cleanup: %v", err)
				}
			}
			start = after
		}
	}
}

func TestCanReplaceIsTheStoreSwapPolicy(t *testing.T) {
	s := domaintest.Snapshot()
	if !lifecycle.CanReplace(nil, &s) {
		t.Fatal("first record refused")
	}
	same := s
	if lifecycle.CanReplace(&s, &same) {
		t.Error("same revision accepted")
	}
	other := s
	other.Revision, other.Session.DeviceID = 2, "d2"
	if lifecycle.CanReplace(&s, &other) {
		t.Error("another device accepted")
	}
	for _, generation := range []model.Generation{2, 4} {
		skip := s
		skip.Revision, skip.Session.Generation = 2, generation
		if lifecycle.CanReplace(&s, &skip) {
			t.Errorf("generation %d accepted from a live generation", generation)
		}
	}
	ended := s
	ended.Revision, ended.Phase = 2, model.PhaseEnded
	if !lifecycle.CanReplace(&s, &ended) {
		t.Error("end refused")
	}
	revived := s
	revived.Revision = 3
	if lifecycle.CanReplace(&ended, &revived) {
		t.Error("ended generation revived")
	}
	vacant, err := lifecycle.VacantAfter(&ended)
	if err != nil {
		t.Fatal(err)
	}
	claimed, _, err := lifecycle.Transition(vacant, lifecycle.Claim{Owner: "next", TimeScale: 1})
	if err != nil || !lifecycle.CanReplace(&ended, &claimed) {
		t.Errorf("claim after end refused: %v", err)
	}
	owner := s
	owner.Revision, owner.Owner = 2, "intruder"
	if lifecycle.CanReplace(&s, &owner) {
		t.Error("owner change accepted within a generation")
	}
	back := s
	back.Revision, back.AppEpoch = 2, 1
	if lifecycle.CanReplace(&s, &back) {
		t.Error("app epoch went back")
	}
}

func TestLegacyStatesMapToPhasesAndOrphanGoesThroughTheTable(t *testing.T) {
	for _, tc := range []struct {
		state      string
		supervisor bool
		want       model.SessionPhase
		orphanable bool
	}{
		{"launching", false, model.PhaseClaimed, true},
		{"launching", true, model.PhaseBooting, true},
		{"relaunching", true, model.PhaseBooting, true},
		{"ready", true, model.PhaseReady, true},
		{"standby", true, model.PhaseReady, true},
		{"stopping", true, model.PhaseStopping, true},
		{"failed", true, model.PhaseFailed, false},
		{"ended", false, model.PhaseEnded, false},
	} {
		snap, ok, err := lifecycle.SnapshotOf(&lifecycle.LegacyFacts{Device: "d1", State: tc.state, HasSupervisor: tc.supervisor, Revision: 3})
		if err != nil || !ok || snap.Phase != tc.want || snap.Session.Generation != 1 || snap.Owner != lifecycle.Unowned {
			t.Fatalf("%s: %+v %v %v", tc.state, snap, ok, err)
		}
		next, err := lifecycle.Orphan(&snap)
		if (err == nil) != tc.orphanable {
			t.Fatalf("%s: orphan err = %v, want orphanable %v", tc.state, err, tc.orphanable)
		}
		if tc.orphanable && (next.Phase != model.PhaseFailed || lifecycle.LegacyState(next.Phase) != "failed" || next.Revision != snap.Revision+1) {
			t.Fatalf("%s: orphan -> %+v", tc.state, next)
		}
	}
	if _, ok, err := lifecycle.SnapshotOf(&lifecycle.LegacyFacts{Device: "d1", State: "building"}); ok || err != nil {
		t.Fatalf("an unknown state has a phase: %v %v", ok, err)
	}
	// the fence: a stale event (another generation or app epoch) is refused by the table
	snap, _, _ := lifecycle.SnapshotOf(&lifecycle.LegacyFacts{Device: "d1", State: "ready", Generation: 4, AppEpoch: 2})
	if _, _, err := lifecycle.Transition(snap, lifecycle.Fault{Session: model.SessionKey{DeviceID: "d1", Generation: 3}, AppEpoch: 2}); err == nil {
		t.Fatal("a Fault for an older generation moved the snapshot")
	}
	if _, _, err := lifecycle.Transition(snap, lifecycle.Fault{Session: snap.Session, AppEpoch: 1}); err == nil {
		t.Fatal("a Fault for an older app epoch moved the snapshot")
	}
}
