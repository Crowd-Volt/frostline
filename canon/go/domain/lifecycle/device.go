package lifecycle

import (
	"fmt"

	"frostline/domain/machine"
	"frostline/domain/model"
)

// DeviceState is the scheduler's view of a device unit (design rev 2 §2, device machine). The session snapshot says
// which generation owns the device; DeviceState says whether its unit can be reached and serves calls.
type DeviceState uint8

// The device states.
const (
	DeviceUnknown DeviceState = iota + 1
	DeviceReachable
	DeviceUnreachable
	DeviceWedged
	DeviceResetting
	DeviceEnded
)

func (s DeviceState) String() string {
	switch s {
	case DeviceUnknown:
		return "unknown"
	case DeviceReachable:
		return "reachable"
	case DeviceUnreachable:
		return "unreachable"
	case DeviceWedged:
		return "wedged"
	case DeviceResetting:
		return "resetting"
	case DeviceEnded:
		return "ended"
	}
	return fmt.Sprintf("lifecycle.DeviceState(%d)", uint8(s))
}

// DeviceStates lists every device state.
func DeviceStates() []DeviceState {
	return []DeviceState{DeviceUnknown, DeviceReachable, DeviceUnreachable, DeviceWedged, DeviceResetting, DeviceEnded}
}

// DeviceEvent is a scheduler observation about a device unit.
type DeviceEvent uint8

// The device events.
const (
	// ProbeSucceeded: the ctrl socket answered.
	ProbeSucceeded DeviceEvent = iota + 1
	// ProbeFailed: the ctrl socket did not answer (startup probe or 10 s probe deadline).
	ProbeFailed
	// UnitGone: the device unit or its process exited.
	UnitGone
	// CallOverdue: a call ran past its deadline plus five seconds.
	CallOverdue
	// StuckCallEnded: the overdue call finally returned.
	StuckCallEnded
	// ResetRequested: down --force or relaunch on the out-of-band reset lane.
	ResetRequested
	// ResetEnded: the reset finished with the device down.
	ResetEnded
	// ResetReady: the reset finished with the device reachable at the new generation.
	ResetReady
)

func (e DeviceEvent) String() string {
	switch e {
	case ProbeSucceeded:
		return "probe_succeeded"
	case ProbeFailed:
		return "probe_failed"
	case UnitGone:
		return "unit_gone"
	case CallOverdue:
		return "call_overdue"
	case StuckCallEnded:
		return "stuck_call_ended"
	case ResetRequested:
		return "reset_requested"
	case ResetEnded:
		return "reset_ended"
	case ResetReady:
		return "reset_ready"
	}
	return fmt.Sprintf("lifecycle.DeviceEvent(%d)", uint8(e))
}

// DeviceEvents lists every device event.
func DeviceEvents() []DeviceEvent {
	return []DeviceEvent{ProbeSucceeded, ProbeFailed, UnitGone, CallOverdue, StuckCallEnded, ResetRequested, ResetEnded,
		ResetReady}
}

func deviceRows() []machine.Row[DeviceState, DeviceEvent] {
	rows := []machine.Row[DeviceState, DeviceEvent]{
		machine.R(DeviceUnknown, ProbeSucceeded, DeviceReachable),
		machine.R(DeviceUnknown, ProbeFailed, DeviceUnreachable),
		machine.R(DeviceUnreachable, ProbeSucceeded, DeviceReachable),
		machine.R(DeviceReachable, CallOverdue, DeviceWedged),
		machine.R(DeviceWedged, StuckCallEnded, DeviceReachable),
		machine.R(DeviceResetting, ResetEnded, DeviceEnded),
		machine.R(DeviceResetting, ResetReady, DeviceReachable),
	}
	// A unit exit ends the device from every live state, and a reset is accepted from every state, Ended included.
	for _, s := range DeviceStates() {
		if s != DeviceEnded {
			rows = append(rows, machine.R(s, UnitGone, DeviceEnded))
		}
		if s != DeviceResetting {
			rows = append(rows, machine.R(s, ResetRequested, DeviceResetting))
		}
	}
	return rows
}

var deviceTable = machine.New(deviceRows()...)

// DeviceTable returns the device transition table. The table is immutable.
func DeviceTable() machine.Table[DeviceState, DeviceEvent] { return deviceTable }

// DeviceEffect is what the scheduler must do to the device's calls after a transition.
type DeviceEffect uint8

// The device effects.
const (
	// FailRunningCall ends the running call: DeviceFailure before injection, OutcomeUnknown after (InjectedOutcome).
	FailRunningCall DeviceEffect = iota + 1
	// RefuseQueuedCalls ends every queued call with StaleSession.
	RefuseQueuedCalls
	// MarkWedged logs a goroutine dump and refuses new mutations with Busy{wedged} until the stuck call ends.
	MarkWedged
	// ClearWedged admits mutations again.
	ClearWedged
	// FenceGeneration bumps the session generation (lifecycle Reset) before any teardown.
	FenceGeneration
)

func (e DeviceEffect) String() string {
	switch e {
	case FailRunningCall:
		return "fail_running_call"
	case RefuseQueuedCalls:
		return "refuse_queued_calls"
	case MarkWedged:
		return "mark_wedged"
	case ClearWedged:
		return "clear_wedged"
	case FenceGeneration:
		return "fence_generation"
	}
	return fmt.Sprintf("lifecycle.DeviceEffect(%d)", uint8(e))
}

// DeviceTransition applies a scheduler event to a device state.
func DeviceTransition(state DeviceState, event DeviceEvent) (DeviceState, []DeviceEffect, error) {
	next, err := deviceTable.Next(state, event)
	if err != nil {
		return 0, nil, err
	}
	var effects []DeviceEffect
	switch event {
	case UnitGone, ResetRequested:
		if state == DeviceReachable || state == DeviceWedged {
			effects = append(effects, FailRunningCall)
		}
		effects = append(effects, RefuseQueuedCalls)
		if event == ResetRequested {
			effects = append([]DeviceEffect{FenceGeneration}, effects...)
		}
	case CallOverdue:
		effects = []DeviceEffect{MarkWedged}
	case StuckCallEnded:
		effects = []DeviceEffect{ClearWedged}
	case ProbeSucceeded, ProbeFailed, ResetEnded, ResetReady:
	}
	return next, effects, nil
}

// CallEnd is how a running call ends when its device fails under it.
func CallEnd(injected bool) model.CommandError {
	if injected {
		return model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown,
			"device exited after the action was sent")
	}
	return model.Fail(model.CodeDeviceFailure, model.StagePlan, model.EffectNone, "device exited before injection")
}

// QueuedEnd is how a queued call ends when its device fails or resets.
func QueuedEnd() model.CommandError {
	return model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "device generation ended")
}
