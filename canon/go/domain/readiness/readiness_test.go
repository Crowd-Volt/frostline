package readiness_test

import (
	"errors"
	"reflect"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/readiness"
)

// Ports test_readiness_matrix and test_readiness_sequences_require_current_verified_facts.

func identity() readiness.Identity {
	return readiness.Identity{Session: domaintest.Session(), AppEpoch: 2}
}

func waiting() readiness.WaitingState {
	return readiness.WaitingState{Identity: identity(), RequiredMarkers: readiness.NewMarkers("extension-ready")}
}

func verified() readiness.HostEvidence {
	return readiness.HostEvidence{Identity: identity(), AppAlive: true, FirstUIPresented: true, AXPresent: true,
		ExtensionMarkers: readiness.NewMarkers("extension-ready")}
}

func TestReadinessMatrix(t *testing.T) {
	if err := readiness.Table().Err(); err != nil {
		t.Fatal(err)
	}
	incomplete := verified()
	incomplete.ExtensionMarkers = nil
	rows := map[[2]string]readiness.Phase{}
	for _, r := range readiness.Table().Rows() {
		rows[[2]string{r.From.String(), r.On.String()}] = r.To
	}
	states := map[readiness.Phase]readiness.State{
		readiness.Waiting: waiting(),
		readiness.Ready:   readiness.ReadyState{Evidence: verified()},
		readiness.Failed:  readiness.FailedState{Identity: identity()},
	}
	type signalCase struct {
		event   readiness.Event
		effects []readiness.Effect
	}
	signals := map[readiness.Signal]signalCase{
		readiness.Verified:        {verified(), []readiness.Effect{readiness.PublishReady{Identity: identity()}}},
		readiness.Incomplete:      {incomplete, []readiness.Effect{readiness.CollectEvidence{Identity: identity()}}},
		readiness.DeadlineReached: {readiness.Deadline{Identity: identity()}, nil},
	}
	for phase, state := range states {
		for signal, c := range signals {
			target, allowed := rows[[2]string{phase.String(), signal.String()}]
			after, effects, err := readiness.Transition(state, c.event)
			if !allowed {
				var illegal *machine.IllegalTransition
				if !errors.As(err, &illegal) {
					t.Errorf("%s on %s: want IllegalTransition, got %v", signal, phase, err)
				}
				continue
			}
			if err != nil || !reflect.DeepEqual(after, states[target]) || !reflect.DeepEqual(effects, c.effects) {
				t.Errorf("%s on %s: %#v %#v %v", signal, phase, after, effects, err)
			}
		}
	}
	for _, mutate := range []func(*readiness.HostEvidence){
		func(e *readiness.HostEvidence) { e.AppAlive = false },
		func(e *readiness.HostEvidence) { e.FirstUIPresented = false },
		func(e *readiness.HostEvidence) { e.AXPresent = false },
	} {
		evidence := verified()
		mutate(&evidence)
		after, effects, err := readiness.Transition(waiting(), evidence)
		if err != nil || !reflect.DeepEqual(after, waiting()) ||
			!reflect.DeepEqual(effects, []readiness.Effect{readiness.CollectEvidence{Identity: identity()}}) {
			t.Errorf("partial evidence: %#v %#v %v", after, effects, err)
		}
	}
}

func TestReadinessSequencesRequireCurrentVerifiedFacts(t *testing.T) {
	rng := domaintest.Rand(837)
	coin := func() bool { return rng.IntN(2) == 0 }
	for range 128 {
		var state readiness.State = waiting()
		for range 32 {
			session := domaintest.Session()
			if coin() {
				session.Generation = 4
			}
			id := readiness.Identity{Session: session, AppEpoch: model.AppEpoch(2 + rng.IntN(2))}
			evidence := readiness.HostEvidence{Identity: id, AppAlive: coin(), FirstUIPresented: coin(), AXPresent: coin()}
			if coin() {
				evidence.ExtensionMarkers = readiness.NewMarkers("extension-ready")
			}
			var event readiness.Event = evidence
			if rng.IntN(3) == 2 {
				event = readiness.Deadline{Identity: id}
			}
			after, effects, err := readiness.Transition(state, event)
			var illegal *machine.IllegalTransition
			if errors.As(err, &illegal) {
				continue
			}
			if err != nil {
				t.Fatal(err)
			}
			if id != identity() {
				t.Fatalf("foreign identity %+v accepted", id)
			}
			state = after
			if ready, ok := state.(readiness.ReadyState); ok {
				if !reflect.DeepEqual(ready.Evidence, verified()) ||
					!reflect.DeepEqual(effects, []readiness.Effect{readiness.PublishReady{Identity: identity()}}) {
					t.Fatalf("ready on %#v", ready.Evidence)
				}
			}
			if _, still := state.(readiness.WaitingState); !still {
				if _, _, err := readiness.Transition(state, verified()); !errors.As(err, &illegal) {
					t.Fatal("a settled readiness accepted more evidence")
				}
			}
		}
	}
}
