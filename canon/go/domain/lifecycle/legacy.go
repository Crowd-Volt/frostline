package lifecycle

import (
	"frostline/domain/model"
)

// The session store keeps a device's record as the legacy document (session.json's fields). This file is the one mapping
// between that document's `state` and the lifecycle phases (W2-lifecycle design 2.2), so the table, not a second rule, decides
// what a record becomes.

// LegacyState names the document `state` a phase is stored as. A reset generation that has not started and a claimed one are
// both "launching"; cleaning and cleaned are the failed and ended records of the Python vocabulary.
func LegacyState(p model.SessionPhase) string {
	switch p {
	case model.PhaseClaimed, model.PhaseBooting, model.PhaseResetting:
		return "launching"
	case model.PhaseReady:
		return "ready"
	case model.PhaseStopping:
		return "stopping"
	case model.PhaseFailed, model.PhaseCleaning:
		return "failed"
	case model.PhaseEnded, model.PhaseCleaned:
		return "ended"
	}
	return ""
}

// BoxState is the box's state folder, passed with a write of a session record that the box itself makes: the store then records
// which app-run folder beneath it the record's run got. A person's write passes none.
type BoxState string

// Fence is the core's stale-write fence, the document's `fence` field. Only the core writes it. (`generation` in the
// document is the app's frame count and belongs to the CLI.)
type Fence struct {
	Generation model.Generation `json:"generation"`
	AppEpoch   model.AppEpoch   `json:"app_epoch"`
}

// LegacyFacts are the fields of a stored session document the phase mapping and the fence read.
type LegacyFacts struct {
	Device model.DeviceID
	// Owner is the device's owner from the ownership store; "" (a single-user box) is stored as Unowned.
	Owner model.Owner
	// State is the document's `state`.
	State string
	// HasSupervisor is true when the document names a supervisor pid: a launching record with one is booting, one without is
	// only claimed.
	HasSupervisor bool
	// Generation and AppEpoch are the document's Fence; a record the core never fenced has none (generation 1, epoch 0).
	Generation model.Generation
	AppEpoch   model.AppEpoch
	// Revision is the store row's doc_rev.
	Revision  model.Revision
	TimeScale model.TimeScale
}

// Unowned is the owner a single-user box's snapshot carries (a Snapshot always has one).
const Unowned model.Owner = "unowned"

// SnapshotOf builds the lifecycle snapshot of a stored document. ok is false for a state the table has no phase for.
//
//	booting, launching: no supervisor -> Claimed, supervisor -> Booting
//	launch-pending, first-ui, relaunching -> Booting    ready, standby -> Ready    stopping, failing -> Stopping
//	failed -> Failed                                    ended -> Ended
func SnapshotOf(f *LegacyFacts) (snap model.Snapshot, ok bool, err error) {
	var phase model.SessionPhase
	switch f.State {
	case StateBooting, StateLaunching:
		phase = model.PhaseClaimed
		if f.HasSupervisor {
			phase = model.PhaseBooting
		}
	case StateLaunchPending, StateFirstUI, StateRelaunching:
		phase = model.PhaseBooting
	case StateReady, StateStandby:
		phase = model.PhaseReady
	case StateStopping, StateFailing:
		phase = model.PhaseStopping
	case StateFailed:
		phase = model.PhaseFailed
	case StateEnded:
		phase = model.PhaseEnded
	default:
		return model.Snapshot{}, false, nil
	}
	owner, scale, generation := f.Owner, f.TimeScale, f.Generation
	if owner == "" {
		owner = Unowned
	}
	if scale == 0 {
		scale = 1
	}
	if generation == 0 {
		generation = 1
	}
	snap = model.Snapshot{Owner: owner, Session: model.SessionKey{DeviceID: f.Device, Generation: generation},
		Revision: f.Revision, AppEpoch: f.AppEpoch, TimeScale: scale, Phase: phase}
	if verr := snap.Validate(); verr != nil {
		return model.Snapshot{}, false, verr
	}
	return snap, true, nil
}

// Orphan is the verdict on a live phase whose supervisor is gone: the Fault event, fenced by the snapshot's own generation
// and app epoch, through the table. It is Failed (the record the run keeps for `doctor --last`), as read_session's synthesised
// orphan always was; an illegal phase (already terminal or failed) is the table's refusal.
func Orphan(s *model.Snapshot) (model.Snapshot, error) {
	next, _, err := Transition(*s, Fault{Session: s.Session, AppEpoch: s.AppEpoch})
	return next, err
}
