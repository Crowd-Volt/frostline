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

// Review finding 8: the reset fence, unit exit and the device mirror.

func TestResetBumpsTheGenerationBeforeTeardown(t *testing.T) {
	for _, phase := range model.SessionPhases() {
		snap := domaintest.Snapshot()
		snap.Phase = phase
		id := lifecycle.SessionEvent{Session: snap.Session, AppEpoch: snap.AppEpoch}
		after, effects, resetErr := lifecycle.Transition(snap, lifecycle.Reset(id))
		if phase.Terminal() || phase == model.PhaseResetting {
			var illegal *machine.IllegalTransition
			if !errors.As(resetErr, &illegal) {
				t.Errorf("%s: reset accepted: %v", phase, resetErr)
			}
			continue
		}
		if resetErr != nil {
			t.Fatalf("%s: %v", phase, resetErr)
		}
		want := snap
		want.Session.Generation++
		want.Phase, want.AppEpoch, want.Revision = model.PhaseResetting, 0, snap.Revision+1
		if after != want {
			t.Errorf("%s: %+v", phase, after)
		}
		kill := []lifecycle.Effect{{Kind: lifecycle.KillGeneration, Session: snap.Session, AppEpoch: snap.AppEpoch}}
		if !reflect.DeepEqual(effects, kill) {
			t.Errorf("%s: effects %+v", phase, effects)
		}
		if !lifecycle.CanReplace(&snap, &after) {
			t.Errorf("%s: the store would refuse the fence", phase)
		}
		// The fenced generation's late events no longer apply.
		if _, _, err := lifecycle.Transition(after, lifecycle.Stop(id)); err == nil {
			t.Errorf("%s: a late event for the fenced generation applied", phase)
		}
		// Resetting ends Ended, or boots again in the new generation.
		next := lifecycle.SessionEvent{Session: after.Session, AppEpoch: 0}
		ended, _, err := lifecycle.Transition(after, lifecycle.FinishedCleanup(next))
		if err != nil || ended.Phase != model.PhaseEnded {
			t.Errorf("%s: reset end %+v %v", phase, ended, err)
		}
		booted, effects, err := lifecycle.Transition(after, lifecycle.Start(next))
		if err != nil || booted.Phase != model.PhaseBooting || booted.AppEpoch != 1 ||
			!reflect.DeepEqual(effects, []lifecycle.Effect{{Kind: lifecycle.StartProcess, Session: after.Session, AppEpoch: 1}}) {
			t.Errorf("%s: reset relaunch %+v %+v %v", phase, booted, effects, err)
		}
	}
}

func TestResetFenceIsTheOnlyLiveGenerationBump(t *testing.T) {
	snap := domaintest.Snapshot()
	reset, _, err := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
	if err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*model.Snapshot){
		"claimed over a live generation": func(s *model.Snapshot) { s.Phase = model.PhaseClaimed },
		"another owner":                  func(s *model.Snapshot) { s.Owner = "intruder" },
		"skipped generation":             func(s *model.Snapshot) { s.Session.Generation++ },
		"nonzero epoch":                  func(s *model.Snapshot) { s.AppEpoch = 1 },
	} {
		bad := reset
		mutate(&bad)
		if lifecycle.CanReplace(&snap, &bad) {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestUnitExitEndsALiveGeneration(t *testing.T) {
	for _, phase := range model.SessionPhases() {
		snap := domaintest.Snapshot()
		snap.Phase = phase
		after, effects, err := lifecycle.Transition(snap, lifecycle.Exited{Session: snap.Session, AppEpoch: snap.AppEpoch})
		switch phase {
		case model.PhaseClaimed, model.PhaseBooting, model.PhaseReady, model.PhaseStopping, model.PhaseResetting:
			if err != nil || after.Phase != model.PhaseEnded || effects != nil {
				t.Errorf("%s: %+v %v", phase, after, err)
			}
		case model.PhaseFailed, model.PhaseCleaning, model.PhaseEnded, model.PhaseCleaned:
			if err == nil {
				t.Errorf("%s: exit accepted", phase)
			}
		}
	}
}

func TestCoreV2RowsAreASubsetOfTheTable(t *testing.T) {
	for _, row := range lifecycle.CoreV2Rows() {
		if to, err := lifecycle.Table().Next(row.From, row.On); err != nil || to != row.To {
			t.Errorf("%s on %s: %s %v", row.From, row.On, to, err)
		}
	}
	if err := lifecycle.Table().Err(); err != nil {
		t.Fatal(err)
	}
}

func TestDeviceMachine(t *testing.T) {
	if err := lifecycle.DeviceTable().Err(); err != nil {
		t.Fatal(err)
	}
	type step struct {
		effects []lifecycle.DeviceEffect
		event   lifecycle.DeviceEvent
		to      lifecycle.DeviceState
	}
	want := map[lifecycle.DeviceState][]step{
		lifecycle.DeviceUnknown: {
			{event: lifecycle.ProbeSucceeded, to: lifecycle.DeviceReachable, effects: nil},
			{event: lifecycle.ProbeFailed, to: lifecycle.DeviceUnreachable, effects: nil},
			{event: lifecycle.UnitGone, to: lifecycle.DeviceEnded, effects: []lifecycle.DeviceEffect{lifecycle.RefuseQueuedCalls}},
		},
		lifecycle.DeviceUnreachable: {
			{event: lifecycle.ProbeSucceeded, to: lifecycle.DeviceReachable, effects: nil},
			{event: lifecycle.UnitGone, to: lifecycle.DeviceEnded, effects: []lifecycle.DeviceEffect{lifecycle.RefuseQueuedCalls}},
		},
		lifecycle.DeviceReachable: {
			{event: lifecycle.CallOverdue, to: lifecycle.DeviceWedged, effects: []lifecycle.DeviceEffect{lifecycle.MarkWedged}},
			{event: lifecycle.UnitGone, to: lifecycle.DeviceEnded, effects: []lifecycle.DeviceEffect{lifecycle.FailRunningCall, lifecycle.RefuseQueuedCalls}},
			{event: lifecycle.ResetRequested, to: lifecycle.DeviceResetting, effects: []lifecycle.DeviceEffect{lifecycle.FenceGeneration, lifecycle.FailRunningCall, lifecycle.RefuseQueuedCalls}},
		},
		lifecycle.DeviceWedged: {
			{event: lifecycle.StuckCallEnded, to: lifecycle.DeviceReachable, effects: []lifecycle.DeviceEffect{lifecycle.ClearWedged}},
			{event: lifecycle.UnitGone, to: lifecycle.DeviceEnded, effects: []lifecycle.DeviceEffect{lifecycle.FailRunningCall, lifecycle.RefuseQueuedCalls}},
		},
		lifecycle.DeviceResetting: {
			{event: lifecycle.ResetEnded, to: lifecycle.DeviceEnded, effects: nil},
			{event: lifecycle.ResetReady, to: lifecycle.DeviceReachable, effects: nil},
			{event: lifecycle.UnitGone, to: lifecycle.DeviceEnded, effects: []lifecycle.DeviceEffect{lifecycle.RefuseQueuedCalls}},
		},
		lifecycle.DeviceEnded: {
			{event: lifecycle.ResetRequested, to: lifecycle.DeviceResetting, effects: []lifecycle.DeviceEffect{lifecycle.FenceGeneration, lifecycle.RefuseQueuedCalls}},
		},
	}
	for _, from := range lifecycle.DeviceStates() {
		for _, event := range lifecycle.DeviceEvents() {
			to, effects, err := lifecycle.DeviceTransition(from, event)
			var expected *step
			for i := range want[from] {
				if want[from][i].event == event {
					expected = &want[from][i]
				}
			}
			if event == lifecycle.ResetRequested && from != lifecycle.DeviceResetting && expected == nil {
				expected = &step{event: event, to: lifecycle.DeviceResetting}
				if from == lifecycle.DeviceWedged {
					expected.effects = []lifecycle.DeviceEffect{lifecycle.FenceGeneration, lifecycle.FailRunningCall,
						lifecycle.RefuseQueuedCalls}
				} else {
					expected.effects = []lifecycle.DeviceEffect{lifecycle.FenceGeneration, lifecycle.RefuseQueuedCalls}
				}
			}
			if expected == nil {
				var illegal *machine.IllegalTransition
				if !errors.As(err, &illegal) {
					t.Errorf("%s on %s: want illegal, got %s %v", event, from, to, err)
				}
				continue
			}
			if err != nil || to != expected.to || !reflect.DeepEqual(effects, expected.effects) {
				t.Errorf("%s on %s: %s %v %v", event, from, to, effects, err)
			}
		}
	}
	if end := lifecycle.CallEnd(true); end.Code != model.CodeOutcomeUnknown || end.Effect != model.EffectUnknown {
		t.Errorf("after injection: %v", end)
	}
	if end := lifecycle.CallEnd(false); end.Code != model.CodeDeviceFailure || end.Effect != model.EffectNone {
		t.Errorf("before injection: %v", end)
	}
	if end := lifecycle.QueuedEnd(); end.Code != model.CodeStaleSession {
		t.Errorf("queued: %v", end)
	}
}
