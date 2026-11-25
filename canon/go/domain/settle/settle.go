// Package settle settles a delivered tap from a continuous window of post-action evidence.
//
// Advance takes the sampling state and one event and returns the next state and a decision: observe again at a
// monotonic instant, or a terminal outcome. Rules:
//
//   - Only Presented observations of the receipt's generation and app epoch, newer than the previous one, count.
//   - A pre-action sample can set the change baseline but cannot prove post-action settlement.
//   - Quiet is anchored at the last corroborated movement, and must last the quiet window measured on sample times.
//   - A queued receipt never settles: a quiet frame does not prove delivery, so nothing may resend.
//   - A different generation or app epoch invalidates the wait.
//   - An exhausted budget without a quiet window ends MovingAtDeadline or EvidenceUnavailable.
package settle

import (
	"fmt"

	"frostline/domain/budget"
	"frostline/domain/machine"
	"frostline/domain/model"
)

// Phase is the settle state tag.
type Phase uint8

// The settle phases.
const (
	Sampling Phase = iota + 1
	Settled
	MovingAtDeadline
	EvidenceUnavailable
	NotDelivered
	Invalidated
)

func (p Phase) String() string {
	switch p {
	case Sampling:
		return "sampling"
	case Settled:
		return "settled"
	case MovingAtDeadline:
		return "moving_at_deadline"
	case EvidenceUnavailable:
		return "evidence_unavailable"
	case NotDelivered:
		return "not_delivered"
	case Invalidated:
		return "invalidated"
	}
	return fmt.Sprintf("settle.Phase(%d)", uint8(p))
}

// Signal classifies one event against the sampling state.
type Signal uint8

// The settle signals.
const (
	Continue Signal = iota + 1
	QuietWindow
	LocalizedLoop
	DeadlineMoving
	DeadlineUncertain
	QueuedReceipt
	NewGeneration
)

func (s Signal) String() string {
	switch s {
	case Continue:
		return "continue"
	case QuietWindow:
		return "quiet_window"
	case LocalizedLoop:
		return "localized_loop"
	case DeadlineMoving:
		return "deadline_moving"
	case DeadlineUncertain:
		return "deadline_uncertain"
	case QueuedReceipt:
		return "queued_receipt"
	case NewGeneration:
		return "new_generation"
	}
	return fmt.Sprintf("settle.Signal(%d)", uint8(s))
}

// Table returns the settle transition table. The table is immutable.
func Table() machine.Table[Phase, Signal] { return table }

var table = machine.New(
	machine.R(Sampling, Continue, Sampling),
	machine.R(Sampling, QuietWindow, Settled),
	machine.R(Sampling, LocalizedLoop, Settled),
	machine.R(Sampling, DeadlineMoving, MovingAtDeadline),
	machine.R(Sampling, DeadlineUncertain, EvidenceUnavailable),
	machine.R(Sampling, QueuedReceipt, NotDelivered),
	machine.R(Sampling, NewGeneration, Invalidated),
)

// Windows are the settle windows in host time.
type Windows struct {
	// Interval is the sampling period.
	Interval model.HostDurationNS
	// Quiet is how long the presentation must stay still.
	Quiet model.HostDurationNS
	// Unchanged is how long after the receipt an unchanged screen may settle.
	Unchanged model.HostDurationNS
}

// Validate requires positive windows.
func (w Windows) Validate() error {
	if w.Interval <= 0 || w.Quiet <= 0 || w.Unchanged <= 0 {
		return &model.InvalidValue{Field: "positive settle windows"}
	}
	return nil
}

// WindowsFromApp converts app-time windows once against the snapshot's time scale.
func WindowsFromApp(snapshot model.Snapshot, interval, quiet, unchanged model.AppMilliseconds) (Windows, error) {
	var w Windows
	var err error
	if w.Interval, err = budget.WallDuration(interval, snapshot.TimeScale); err != nil {
		return Windows{}, err
	}
	if w.Quiet, err = budget.WallDuration(quiet, snapshot.TimeScale); err != nil {
		return Windows{}, err
	}
	if w.Unchanged, err = budget.WallDuration(unchanged, snapshot.TimeScale); err != nil {
		return Windows{}, err
	}
	return w, w.Validate()
}

// Motion is the classified movement between two samples.
type Motion uint8

// The motion classes.
const (
	// MotionUnknown is the zero value: no comparable evidence yet.
	MotionUnknown Motion = iota
	MotionMoving
	MotionStill
)

func (m Motion) String() string {
	switch m {
	case MotionUnknown:
		return "unknown"
	case MotionMoving:
		return "moving"
	case MotionStill:
		return "still"
	}
	return fmt.Sprintf("settle.Motion(%d)", uint8(m))
}

// LoopPolicy lets a small persistent animation (a caret, a spinner) settle: movement confined to at most MaxShare of
// the screen for Hold counts as settled.
type LoopPolicy struct {
	MaxShare float64
	Hold     model.HostDurationNS
}

// Validate requires a share strictly between 0 and 1 and a positive hold.
func (p LoopPolicy) Validate() error {
	if p.MaxShare <= 0 || p.MaxShare >= 1 || p.Hold <= 0 {
		return &model.InvalidValue{Field: "localized motion policy"}
	}
	return nil
}

// LocalizedMotion is the region small movement has stayed inside since Since, last seen at Last.
type LocalizedMotion struct {
	Tiles  *model.TileDamage
	Region model.Rect
	Since  model.MonotonicNS
	Last   model.MonotonicNS
}

// Validate requires 0 <= Since <= Last.
func (l LocalizedMotion) Validate() error {
	if l.Since < 0 || l.Since > l.Last {
		return &model.InvalidValue{Field: "localized motion window"}
	}
	return nil
}

// State is a settle state: *SamplingState or an Outcome.
//
//sumtype:decl
type State interface {
	isState()
	Phase() Phase
}

// Decision is what the caller does next: ObserveAt or stop with an Outcome.
//
//sumtype:decl
type Decision interface{ isDecision() }

// Outcome is a terminal settle result. It is both a State and a Decision.
//
//sumtype:decl
type Outcome interface {
	isOutcome()
	State
	Decision
}

// SamplingState is the in-progress wait. Pointers to observations are shared, never mutated: Previous and LastMoving
// point to the same observation exactly when the previous sample was moving.
type SamplingState struct {
	Receipt     model.ActionReceipt
	Loop        *LoopPolicy
	QuietSince  *model.MonotonicNS
	LastOutside *model.MonotonicNS
	FirstSample *model.MonotonicNS
	Localized   *LocalizedMotion
	Baseline    *model.Presented
	Previous    *model.Presented
	LastMoving  *model.Presented
	Windows     Windows
	Geometry    model.Geometry
	Budget      model.Budget
	LastNow     model.MonotonicNS
	Motion      Motion
	Changed     bool
	Expectation model.Expected
}

// NewSampling starts a wait for receipt. LastNow defaults to the receipt time.
func NewSampling(receipt model.ActionReceipt, b model.Budget, windows Windows, geometry model.Geometry,
	expectation model.Expected) *SamplingState {
	return &SamplingState{
		Receipt:     receipt,
		Budget:      b,
		Windows:     windows,
		Geometry:    geometry,
		Expectation: expectation,
		LastNow:     receiptAt(receipt),
		Motion:      MotionUnknown,
	}
}

type (
	// SettledOutcome is settled at Observation. LocalizedMotion is the region of an accepted persistent loop.
	SettledOutcome struct {
		Observation     *model.Presented
		LocalizedMotion *model.Rect
	}
	// MovingAtDeadlineOutcome ran out of budget while the presentation was still moving.
	MovingAtDeadlineOutcome struct{ LastMoving *model.Presented }
	// EvidenceUnavailableOutcome ran out of budget without a complete quiet or moving observation.
	EvidenceUnavailableOutcome struct{}
	// NotDeliveredOutcome is a queued receipt: there is nothing to settle and nothing may resend.
	NotDeliveredOutcome struct{ Receipt model.QueuedReceipt }
	// InvalidatedOutcome means the session moved to another generation or app epoch.
	InvalidatedOutcome struct {
		Session  model.SessionKey
		AppEpoch model.AppEpoch
	}
)

// ObserveAt asks for the next observation at At.
type ObserveAt struct{ At model.MonotonicNS }

func (*SamplingState) isState()             {}
func (SettledOutcome) isState()             {}
func (MovingAtDeadlineOutcome) isState()    {}
func (EvidenceUnavailableOutcome) isState() {}
func (NotDeliveredOutcome) isState()        {}
func (InvalidatedOutcome) isState()         {}

// Phase returns Sampling.
func (*SamplingState) Phase() Phase { return Sampling }

// Phase returns Settled.
func (SettledOutcome) Phase() Phase { return Settled }

// Phase returns MovingAtDeadline.
func (MovingAtDeadlineOutcome) Phase() Phase { return MovingAtDeadline }

// Phase returns EvidenceUnavailable.
func (EvidenceUnavailableOutcome) Phase() Phase { return EvidenceUnavailable }

// Phase returns NotDelivered.
func (NotDeliveredOutcome) Phase() Phase { return NotDelivered }

// Phase returns Invalidated.
func (InvalidatedOutcome) Phase() Phase { return Invalidated }

func (SettledOutcome) isOutcome()             {}
func (MovingAtDeadlineOutcome) isOutcome()    {}
func (EvidenceUnavailableOutcome) isOutcome() {}
func (NotDeliveredOutcome) isOutcome()        {}
func (InvalidatedOutcome) isOutcome()         {}

func (ObserveAt) isDecision()                  {}
func (SettledOutcome) isDecision()             {}
func (MovingAtDeadlineOutcome) isDecision()    {}
func (EvidenceUnavailableOutcome) isDecision() {}
func (NotDeliveredOutcome) isDecision()        {}
func (InvalidatedOutcome) isDecision()         {}

// Event is a settle event. Check it with ValidateEvent.
//
//sumtype:decl
type Event interface{ isEvent() }

// ValidateEvent checks that e is a Sample or SessionChanged value and that its invariants hold.
func ValidateEvent(e Event) error {
	switch e := e.(type) {
	case Sample:
		return e.Validate()
	case SessionChanged:
		return e.Validate()
	}
	return &model.InvalidValue{Field: "settle event"}
}

// now is the host time of a validated event.
func now(e Event) model.MonotonicNS {
	switch e := e.(type) {
	case Sample:
		return e.At
	case SessionChanged:
		return e.At
	}
	return 0
}

// Sample is one observation attempt at host time At. Observation is nil when the device returned nothing usable.
type Sample struct {
	Observation model.Observation
	At          model.MonotonicNS
}

// SessionChanged reports the live generation and app epoch from a recheck.
type SessionChanged struct {
	Session  model.SessionKey
	At       model.MonotonicNS
	AppEpoch model.AppEpoch
}

func (Sample) isEvent()         {}
func (SessionChanged) isEvent() {}

// Validate requires a non-negative time and a valid observation.
func (s Sample) Validate() error {
	if s.At < 0 {
		return &model.InvalidValue{Field: "sample monotonic instant"}
	}
	if s.Observation != nil {
		return model.ValidateObservation(s.Observation)
	}
	return nil
}

// Validate requires a valid session key and non-negative time and epoch.
func (s SessionChanged) Validate() error {
	if err := s.Session.Validate(); err != nil {
		return err
	}
	if s.At < 0 || s.AppEpoch < 0 {
		return &model.InvalidValue{Field: "session recheck identity"}
	}
	return nil
}

func eventName(e Event) string {
	switch e.(type) {
	case Sample:
		return "Sample"
	case SessionChanged:
		return "SessionChanged"
	}
	return fmt.Sprintf("%T", e)
}

// Validate enforces the sampling invariants.
func (s *SamplingState) Validate() error {
	invalid := func(field string) error { return &model.InvalidValue{Field: field} }
	if err := model.ValidateReceipt(s.Receipt); err != nil {
		return err
	}
	for _, check := range []func() error{s.Budget.Validate, s.Windows.Validate, s.Geometry.Validate,
		s.Expectation.Validate} {
		if err := check(); err != nil {
			return err
		}
	}
	if s.Motion != MotionUnknown && s.Motion != MotionMoving && s.Motion != MotionStill {
		return invalid("settle motion")
	}
	receipt := receiptOf(s.Receipt)
	if s.LastNow < 0 {
		return invalid("settle monotonic instant")
	}
	if s.Motion != MotionUnknown && s.Previous == nil {
		return invalid("motion needs an observation")
	}
	if s.QuietSince != nil && (s.Previous == nil || s.Motion != MotionStill || receipt.At >= *s.QuietSince ||
		*s.QuietSince > s.Previous.Sample.At || s.Previous.Sample.At > s.LastNow) {
		return invalid("quiet window must follow the receipt and end at a known sample")
	}
	if s.Loop != nil {
		if err := s.Loop.Validate(); err != nil {
			return err
		}
	}
	if s.Localized != nil {
		if err := s.Localized.Validate(); err != nil {
			return err
		}
		if s.Loop == nil || s.LastMoving == nil || receipt.At > s.Localized.Since ||
			s.Localized.Last != s.LastMoving.Sample.At {
			return invalid("localized motion requires current scoped movement")
		}
	}
	for _, at := range []*model.MonotonicNS{s.FirstSample, s.LastOutside} {
		if at != nil && (*at < receipt.At || *at > s.LastNow) {
			return invalid("scoped motion time")
		}
	}
	for _, observation := range []*model.Presented{s.Baseline, s.Previous, s.LastMoving} {
		if observation == nil {
			continue
		}
		if err := model.ValidateObservation(*observation); err != nil {
			return err
		}
		sample := observation.Sample
		if sample.Session != receipt.Session || sample.AppEpoch != receipt.AppEpoch || sample.At > s.LastNow {
			return invalid("tracked sample identity and time")
		}
	}
	return nil
}

func receiptOf(r model.ActionReceipt) model.Receipt {
	receipt, _ := model.ReceiptOf(r)
	return receipt
}

func receiptAt(r model.ActionReceipt) model.MonotonicNS { return receiptOf(r).At }

func axOf(observation *model.Presented) *model.AX {
	if observation == nil {
		return nil
	}
	for _, item := range observation.Evidence {
		if ax, ok := item.(model.AX); ok {
			return &ax
		}
	}
	return nil
}

func meets(requirement model.Expectation, s *SamplingState, ax *model.AX) bool {
	switch requirement {
	case model.ExpectChange:
		return s.Changed
	case model.ExpectVisible:
		if ax == nil || !ax.TargetPresent || !ax.Hit || ax.Frame == nil || ax.StableReads < 2 {
			return false
		}
		frame := ax.Frame
		width, height := s.Geometry.Bounds(frame.Space)
		cx := float64(frame.X) + float64(frame.Width)/2
		cy := float64(frame.Y) + float64(frame.Height)/2
		return 0 <= cx && cx < float64(width) && 0 <= cy && cy < float64(height)
	case model.ExpectGone:
		if ax == nil || ax.StableReads < 2 {
			return false
		}
		present := ax.TargetPresent
		if ax.GoneTargetPresent != nil {
			present = *ax.GoneTargetPresent
		}
		return !present
	case model.ExpectNavigated:
		baseline := axOf(s.Baseline)
		return ax != nil && ax.StableReads >= 2 && ax.ScreenID != "" && baseline != nil &&
			baseline.ScreenID != "" && ax.ScreenID != baseline.ScreenID
	}
	return false
}

// expectationMet requires every member; the empty set (no expectation) is met.
func expectationMet(s *SamplingState, current *model.Presented) bool {
	ax := axOf(current)
	for _, requirement := range s.Expectation.Requirements() {
		if !meets(requirement, s, ax) {
			return false
		}
	}
	return true
}

func motionOf(s *SamplingState, current *model.Presented) Motion {
	previous := s.Previous
	if previous == nil {
		previous = s.Baseline
	}
	var relevant []model.Evidence
	if previous != nil {
		relevant = previous.Evidence
	}
	receiptAt := receiptOf(s.Receipt).At
	if current.PresentedAt > receiptAt {
		for _, item := range current.Evidence {
			if hash, ok := item.(model.LayerHash); ok && hash.Pinned {
				for _, prior := range relevant {
					if priorHash, ok := prior.(model.LayerHash); ok && priorHash.Pinned {
						if priorHash.Value == hash.Value {
							return MotionStill
						}
						return MotionMoving
					}
				}
			}
		}
	}
	for _, item := range current.Evidence {
		if activity, ok := item.(model.Activity); ok {
			for _, prior := range relevant {
				if priorActivity, ok := prior.(model.Activity); ok {
					if activity.Count < priorActivity.Count {
						return MotionUnknown
					}
					if activity.Count > priorActivity.Count && activity.Damage != nil {
						return MotionMoving
					}
					return MotionStill
				}
			}
		}
	}
	if current.PresentedAt > receiptAt {
		for _, item := range current.Evidence {
			if diff, ok := item.(model.PixelDiff); ok {
				if diff.Changed == nil {
					return MotionStill
				}
				return MotionMoving
			}
		}
	}
	return MotionUnknown
}

func mergeRegion(left, right model.Rect) model.Rect {
	x, y := min(left.X, right.X), min(left.Y, right.Y)
	width := max(left.X+left.Width, right.X+right.Width) - x
	height := max(left.Y+left.Height, right.Y+right.Height) - y
	return model.Rect{X: x, Y: y, Width: width, Height: height, Space: right.Space}
}

func small(s *SamplingState, region model.Rect, policy LoopPolicy, tiles *model.TileDamage) bool {
	width, height := s.Geometry.Bounds(region.Space)
	if region.X < 0 || region.X+region.Width > width || region.Y < 0 || region.Y+region.Height > height {
		return false
	}
	if tiles != nil {
		return float64(len(tiles.Tiles)) <= policy.MaxShare*float64(tiles.Total)
	}
	// Python evaluates max_share * width * height left to right in floating point.
	return float64(region.Width*region.Height) <= policy.MaxShare*float64(width)*float64(height)
}

func localized(s *SamplingState, observation *model.Presented, firstAt model.MonotonicNS) (*LocalizedMotion,
	*model.MonotonicNS) {
	policy := s.Loop
	at := observation.Sample.At
	if policy == nil {
		return nil, nil
	}
	var damage *model.Rect
	var tiles *model.TileDamage
	for _, item := range observation.Evidence {
		switch item := item.(type) {
		case model.Activity:
			damage = item.Damage
		case model.PixelDiff:
			if damage == nil {
				damage, tiles = item.Changed, item.TileDamage
			}
		case model.LayerHash, model.LayerHashUnavailable, model.AX:
		}
	}
	if damage == nil || !small(s, *damage, *policy, tiles) {
		return nil, &at
	}
	prior := s.Localized
	outside := s.LastOutside
	if prior != nil {
		if prior.Region.Space == damage.Space {
			region := mergeRegion(prior.Region, *damage)
			var merged *model.TileDamage
			if tiles != nil && prior.Tiles != nil && tiles.Total == prior.Tiles.Total {
				union := prior.Tiles.Union(*tiles)
				merged = &union
			}
			if small(s, region, *policy, merged) {
				return &LocalizedMotion{Region: region, Since: prior.Since, Last: at, Tiles: merged}, outside
			}
		}
		last := prior.Last
		outside = &last
	}
	since := firstAt
	if outside != nil {
		since = *outside
	}
	return &LocalizedMotion{Region: *damage, Since: min(since, at), Last: at, Tiles: tiles}, outside
}

// set reports whether an optional instant is set. Python treats these with `or`, where 0 is falsy; a monotonic 0 never
// occurs after a receipt in practice, but the rule is kept so that decisions match the Python reference exactly.
func set(at *model.MonotonicNS) bool { return at != nil && *at != 0 }

func instant(at model.MonotonicNS) *model.MonotonicNS { return &at }

func unverified(s *SamplingState, now model.MonotonicNS, baseline *model.Presented) *SamplingState {
	next := *s
	next.LastNow = now
	next.Baseline = baseline
	next.QuietSince = nil
	next.Motion = MotionUnknown
	if !set(s.FirstSample) {
		next.FirstSample = nil
		if now >= receiptOf(s.Receipt).At {
			next.FirstSample = instant(now)
		}
	}
	return &next
}

func track(s *SamplingState, event Sample) *SamplingState {
	presented, ok := event.Observation.(model.Presented)
	if !ok {
		return unverified(s, event.At, s.Baseline)
	}
	observation := &presented
	stamp, receipt := observation.Sample, receiptOf(s.Receipt)
	if stamp.Session != receipt.Session || stamp.AppEpoch != receipt.AppEpoch || stamp.At > event.At {
		return unverified(s, event.At, s.Baseline)
	}
	previous := s.Previous
	if previous == nil {
		previous = s.Baseline
	}
	if previous != nil && (stamp.Sequence <= previous.Sample.Sequence || stamp.At <= previous.Sample.At) {
		return unverified(s, event.At, s.Baseline)
	}
	if stamp.At <= receipt.At {
		baseline := s.Baseline
		if s.Previous == nil {
			baseline = observation
		}
		return unverified(s, event.At, baseline)
	}

	var activity *model.Activity
	if len(observation.Evidence) != 1 || !isPixelDiff(observation.Evidence[0]) {
		for _, item := range observation.Evidence {
			if a, ok := item.(model.Activity); ok {
				activity = &a
				break
			}
		}
	}
	if observation.PresentedAt <= receipt.At && (activity == nil || axOf(observation) == nil) {
		return unverified(s, event.At, s.Baseline)
	}

	visual := motionOf(s, observation)
	motion := visual
	if activity != nil && activity.AnimationPending {
		motion = MotionMoving
	}
	changed := s.Changed || visual == MotionMoving
	first := stamp.At
	if set(s.FirstSample) {
		first = *s.FirstSample
	}
	moving, loc, outside := s.LastMoving, s.Localized, s.LastOutside
	var quietSince *model.MonotonicNS
	switch {
	case motion == MotionMoving:
		moving = observation
		loc, outside = localized(s, observation, first)
	case motion == MotionStill && expectationMet(s, observation):
		// A still sample corroborates quiet since the previous moving capture.
		anchor := stamp.At
		if moving != nil && s.Previous == moving {
			anchor = moving.Sample.At
		}
		quietSince = instant(anchor)
		if set(s.QuietSince) {
			quietSince = s.QuietSince
		}
	}
	return &SamplingState{
		Receipt:     s.Receipt,
		Budget:      s.Budget,
		Windows:     s.Windows,
		Geometry:    s.Geometry,
		Expectation: s.Expectation,
		LastNow:     event.At,
		Baseline:    s.Baseline,
		Previous:    observation,
		QuietSince:  quietSince,
		Changed:     changed,
		Motion:      motion,
		LastMoving:  moving,
		Loop:        s.Loop,
		Localized:   loc,
		FirstSample: instant(first),
		LastOutside: outside,
	}
}

// LastAccepted is the newest sample the settle has accepted once it has seen sample: the Previous that Advance decides
// from. A sample it refuses (another session, out of order, not after the receipt) leaves the earlier one, or nil. It is for
// a caller that must know where an outcome that carries no observation ended.
func LastAccepted(s *SamplingState, sample Sample) *model.Presented { return track(s, sample).Previous }

func isPixelDiff(e model.Evidence) bool {
	_, ok := e.(model.PixelDiff)
	return ok
}

func classify(s *SamplingState, event Event) (Signal, *SamplingState, error) {
	receipt := receiptOf(s.Receipt)
	if now(event) < max(s.LastNow, receipt.At) {
		return 0, nil, &machine.IllegalTransition{State: Sampling.String(), Event: eventName(event)}
	}
	if changed, ok := event.(SessionChanged); ok &&
		(changed.Session != receipt.Session || changed.AppEpoch != receipt.AppEpoch) {
		return NewGeneration, s, nil
	}
	if _, queued := s.Receipt.(model.QueuedReceipt); queued {
		return QueuedReceipt, s, nil
	}
	sample, isSample := event.(Sample)
	if isSample {
		s = track(s, sample)
	} else {
		s = unverified(s, now(event), s.Baseline)
	}
	if err := s.Validate(); err != nil {
		return 0, nil, err
	}
	latest := s.Previous
	if isSample && s.QuietSince != nil && latest != nil &&
		model.HostDurationNS(latest.Sample.At-*s.QuietSince) >= s.Windows.Quiet &&
		(s.Changed || model.HostDurationNS(latest.Sample.At-receipt.At) >= s.Windows.Unchanged) {
		return QuietWindow, s, nil
	}
	region, loop := s.Localized, s.Loop
	if isSample && s.Motion != MotionUnknown && latest != nil && region != nil && loop != nil &&
		model.HostDurationNS(latest.Sample.At-region.Last) <= s.Windows.Quiet &&
		model.HostDurationNS(latest.Sample.At-region.Since) >= loop.Hold && expectationMet(s, latest) {
		return LocalizedLoop, s, nil
	}
	if budget.Exhausted(s.Budget, now(event)) {
		moving := s.LastMoving
		if moving != nil && model.HostDurationNS(now(event)-moving.Sample.At) <= s.Windows.Quiet {
			return DeadlineMoving, s, nil
		}
		return DeadlineUncertain, s, nil
	}
	return Continue, s, nil
}

// Advance applies one event. It uses actual sample times and anchors quiet at the last corroborated movement. An
// event at an earlier host time than the state has seen, or any event after an outcome, is *machine.IllegalTransition;
// an invalid input is *model.InvalidValue.
func Advance(state State, event Event) (State, Decision, error) {
	if err := ValidateEvent(event); err != nil {
		return nil, nil, err
	}
	var s *SamplingState
	switch state := state.(type) {
	case *SamplingState:
		if state == nil {
			return nil, nil, &model.InvalidValue{Field: "settle state"}
		}
		s = state
	case SettledOutcome, MovingAtDeadlineOutcome, EvidenceUnavailableOutcome, NotDeliveredOutcome, InvalidatedOutcome:
		return nil, nil, &machine.IllegalTransition{State: state.Phase().String(), Event: eventName(event)}
	default:
		return nil, nil, &model.InvalidValue{Field: "settle state"}
	}
	if err := s.Validate(); err != nil {
		return nil, nil, err
	}
	signal, s, err := classify(s, event)
	if err != nil {
		return nil, nil, err
	}
	target, err := table.Next(Sampling, signal)
	if err != nil {
		return nil, nil, err
	}
	var outcome Outcome
	switch target {
	case Sampling:
		at := min(s.Budget.Deadline, budget.Add(now(event), s.Windows.Interval))
		return s, ObserveAt{At: at}, nil
	case Settled:
		var region *model.Rect
		if signal == LocalizedLoop && s.Localized != nil {
			r := s.Localized.Region
			region = &r
		}
		outcome = SettledOutcome{Observation: s.Previous, LocalizedMotion: region}
	case MovingAtDeadline:
		outcome = MovingAtDeadlineOutcome{LastMoving: s.LastMoving}
	case EvidenceUnavailable:
		outcome = EvidenceUnavailableOutcome{}
	case NotDelivered:
		if queued, ok := s.Receipt.(model.QueuedReceipt); ok {
			outcome = NotDeliveredOutcome{Receipt: queued}
		}
	case Invalidated:
		if changed, ok := event.(SessionChanged); ok {
			outcome = InvalidatedOutcome{Session: changed.Session, AppEpoch: changed.AppEpoch}
		}
	}
	if outcome == nil {
		return nil, nil, machine.Illegal(Sampling, signal)
	}
	return outcome, outcome, nil
}
