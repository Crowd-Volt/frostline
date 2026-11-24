package settle_test

import (
	"errors"
	"reflect"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/settle"
)

// Ports SettleTest from test_core_v2_domain.py and the settle matrix from test_core_v2_machines.py.

const ms = model.MonotonicNS(1_000_000)

func feed(t *testing.T, state settle.State, o *model.Presented) (settle.State, settle.Decision) {
	t.Helper()
	next, decision, err := domaintest.Feed(state, o)
	if err != nil {
		t.Fatalf("feed %d: %v", o.Sample.At, err)
	}
	return next, decision
}

func advance(t *testing.T, state settle.State, event settle.Event) (settle.State, settle.Decision) {
	t.Helper()
	next, decision, err := settle.Advance(state, event)
	if err != nil {
		t.Fatalf("advance: %v", err)
	}
	return next, decision
}

func sample(at model.MonotonicNS, o model.Observation) settle.Sample {
	return settle.Sample{At: at, Observation: o}
}

func missing(at model.MonotonicNS) model.Missing {
	return model.Missing{Sample: domaintest.Observed(at).Sample}
}

func damage() model.Rect { return domaintest.Damage() }

func moved(r model.Rect) model.Evidence { return domaintest.Moved(r) }

func equal(t *testing.T, got, want any) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got  %#v\nwant %#v", got, want)
	}
}

func sampling(t *testing.T, state settle.State) *settle.SamplingState {
	t.Helper()
	s, ok := state.(*settle.SamplingState)
	if !ok {
		t.Fatalf("not sampling: %#v", state)
	}
	return s
}

func settled(o *model.Presented, region *model.Rect) settle.SettledOutcome {
	return settle.SettledOutcome{Observation: o, LocalizedMotion: region}
}

func illegal(t *testing.T, err error) {
	t.Helper()
	var bad *machine.IllegalTransition
	if !errors.As(err, &bad) {
		t.Fatalf("want IllegalTransition, got %v", err)
	}
}

func TestProbeAtDeadlineCanCompleteQuietWindow(t *testing.T) {
	state, _ := feed(t, domaintest.State(), domaintest.Observed(176))
	state, decision := feed(t, state, domaintest.Observed(188))
	equal(t, decision, settle.ObserveAt{At: domaintest.Budget().Deadline})
	final := domaintest.Observed(200)
	state, decision = feed(t, state, final)
	equal(t, state, settled(final, nil))
	equal(t, decision, settled(final, nil))
}

func TestSinglePostActionSampleCannotSettle(t *testing.T) {
	state, decision := feed(t, domaintest.State(), domaintest.Observed(200))
	equal(t, state, settle.EvidenceUnavailableOutcome{})
	equal(t, decision, settle.EvidenceUnavailableOutcome{})
}

func TestPreActionSampleIsUsedOnlyAsChangeBaseline(t *testing.T) {
	baseline := domaintest.Observed(97, model.LayerHash{Value: "before", Pinned: true})
	state, _ := advance(t, domaintest.State(), sample(domaintest.Receipt().At, *baseline))
	equal(t, sampling(t, state).Baseline, baseline)
	after := model.LayerHash{Value: "after", Pinned: true}
	state, _ = feed(t, state, domaintest.Observed(101, after))
	if got := sampling(t, state).Motion; got != settle.MotionMoving {
		t.Fatalf("motion %s", got)
	}
	state, _ = feed(t, state, domaintest.Observed(103, after))
	fresh := domaintest.Observed(127, after)
	_, decision := feed(t, state, fresh)
	equal(t, decision, settled(fresh, nil))
}

func TestUnchangedWaitIsMeasuredFromReceipt(t *testing.T) {
	state, _ := feed(t, domaintest.State(), domaintest.Observed(101))
	state, decision := feed(t, state, domaintest.Observed(125))
	if _, ok := decision.(settle.ObserveAt); !ok {
		t.Fatalf("decision %#v", decision)
	}
	last := domaintest.Observed(136)
	_, decision = feed(t, state, last)
	equal(t, decision, settled(last, nil))
}

func TestUnpinnedLayersFallBackAndPendingAnimationBlocks(t *testing.T) {
	priors := []model.Evidence{model.LayerHashUnavailable{}, domaintest.Still()}
	state, _ := feed(t, domaintest.State(), domaintest.Observed(161, priors...))
	d := damage()
	moving := domaintest.Observed(200, model.LayerHash{Value: "hash"}, domaintest.Still(),
		model.Activity{Count: 7, Damage: &d, AnimationPending: true, DemandServed: "request"})
	_, decision := feed(t, state, moving)
	equal(t, decision, settle.MovingAtDeadlineOutcome{LastMoving: moving})
	fallback := domaintest.Observed(200, priors...)
	_, decision = feed(t, state, fallback)
	equal(t, decision, settled(fallback, nil))
}

func TestActivityCounterAndDamageDistinguishMovement(t *testing.T) {
	state, _ := feed(t, domaintest.State(), domaintest.Observed(160, model.Activity{Count: 10, DemandServed: "frame"}))
	d := damage()
	movement := domaintest.Observed(200, model.Activity{Count: 11, Damage: &d, DemandServed: "frame"})
	_, decision := feed(t, state, movement)
	equal(t, decision, settle.MovingAtDeadlineOutcome{LastMoving: movement})
	restart := domaintest.Observed(200, model.Activity{Count: 2, Damage: &d, DemandServed: "frame"})
	_, decision = feed(t, state, restart)
	equal(t, decision, settle.EvidenceUnavailableOutcome{})
}

func TestExpectationsRequireTheirOwnEvidenceAndVisualQuiet(t *testing.T) {
	// x=700 is onscreen in landscape interface space, but not on the display.
	frame := model.Rect{X: 700, Y: 25, Width: 30, Height: 30, Space: model.SpaceInterface}
	visible := model.AX{TargetPresent: true, Hit: true, Frame: &frame, StableReads: 2, ScreenID: "before"}
	gone := model.AX{StableReads: 2, ScreenID: "before"}
	notPresent := false
	both := visible
	both.GoneTargetPresent = &notPresent
	displayFrame := frame
	displayFrame.Space = model.SpaceDisplay
	offscreen := visible
	offscreen.Frame = &displayFrame
	navigated := visible
	navigated.ScreenID = "after"
	unhittable := visible
	unhittable.Hit = false
	none := model.ExpectNothing
	vis, gon, chg, nav := model.Expect(model.ExpectVisible), model.Expect(model.ExpectGone),
		model.Expect(model.ExpectChange), model.Expect(model.ExpectNavigated)
	visibleChange := model.Expect(model.ExpectVisible, model.ExpectChange)
	visibleGone := model.Expect(model.ExpectVisible, model.ExpectGone)
	expectations := []model.Expected{none, vis, gon, chg, nav, visibleChange, visibleGone}
	still := domaintest.Still()
	cases := []struct {
		name     string
		evidence []model.Evidence
		settles  []model.Expected
		changed  bool
	}{
		{name: "visual only", evidence: []model.Evidence{still}, changed: false, settles: []model.Expected{none}},
		{name: "AX only", evidence: []model.Evidence{visible}, changed: false, settles: nil},
		{name: "visible", evidence: []model.Evidence{still, visible}, changed: false, settles: []model.Expected{none, vis}},
		{name: "absent", evidence: []model.Evidence{still, gone}, changed: false, settles: []model.Expected{none, gon}},
		{name: "offscreen", evidence: []model.Evidence{still, offscreen}, changed: false, settles: []model.Expected{none}},
		{name: "unhittable", evidence: []model.Evidence{still, unhittable}, changed: false, settles: []model.Expected{none}},
		{name: "moving", evidence: []model.Evidence{moved(damage()), visible}, changed: true, settles: nil},
		{name: "changed", evidence: []model.Evidence{still}, changed: true, settles: []model.Expected{none, chg}},
		{name: "visible and changed", evidence: []model.Evidence{still, visible}, changed: true, settles: []model.Expected{none, vis, chg, visibleChange}},
		{name: "visible and gone", evidence: []model.Evidence{still, both}, changed: false, settles: []model.Expected{none, vis, gon, visibleGone}},
		{name: "navigated", evidence: []model.Evidence{still, navigated}, changed: false, settles: []model.Expected{none, vis, nav}},
	}
	baseline := domaintest.Observed(97, visible)
	for _, c := range cases {
		for _, expectation := range expectations {
			initial := domaintest.State()
			initial.Expectation = expectation
			state, _ := advance(t, initial, sample(domaintest.Receipt().At, *baseline))
			if c.changed {
				state, _ = feed(t, state, domaintest.Observed(120, moved(damage())))
			}
			state, decision := feed(t, state, domaintest.Observed(160, c.evidence...))
			if _, sampling := state.(*settle.SamplingState); sampling {
				_, decision = feed(t, state, domaintest.Observed(200, c.evidence...))
			}
			want := false
			for _, e := range c.settles {
				want = want || e == expectation
			}
			if _, got := decision.(settle.SettledOutcome); got != want {
				t.Errorf("%s with %s: settled %v, want %v", c.name, expectation, got, want)
			}
		}
	}
}

func TestStaticScreenCanSettleOnFreshAXPlusActivityWithoutRender(t *testing.T) {
	d := damage()
	ax := model.AX{TargetPresent: true, Hit: true, Frame: &d, StableReads: 2}
	activity := model.Activity{Count: 7}
	channelSets := [][]model.Evidence{{ax, activity}, {ax}, {activity}, {ax, domaintest.Still()}}
	for i, channels := range channelSets {
		initial := domaintest.State()
		initial.Expectation = model.Expect(model.ExpectVisible)
		state, _ := feed(t, initial, domaintest.ObservedDrawn(140, 90, channels...))
		state, _ = feed(t, state, domaintest.ObservedDrawn(160, 90, channels...))
		final := domaintest.ObservedDrawn(200, 90, channels...)
		_, result := feed(t, state, final)
		var want settle.Decision = settle.EvidenceUnavailableOutcome{}
		if i == 0 {
			want = settled(final, nil)
		}
		equal(t, result, want)
	}
}

func TestInvalidSamplingInternalsAreRejected(t *testing.T) {
	invalid := func(s *settle.SamplingState) {
		t.Helper()
		var bad *model.InvalidValue
		if err := s.Validate(); !errors.As(err, &bad) {
			t.Errorf("want InvalidValue, got %v", err)
		}
		if _, _, err := settle.Advance(s, sample(300, nil)); !errors.As(err, &bad) {
			t.Errorf("Advance accepted an invalid state: %v", err)
		}
	}
	s := domaintest.State()
	s.Motion = settle.MotionMoving
	invalid(s)
	s = domaintest.State()
	quiet := model.MonotonicNS(-1)
	s.QuietSince = &quiet
	invalid(s)
	s = domaintest.State()
	s.Previous = domaintest.Observed(140)
	invalid(s)
	state, _ := feed(t, domaintest.State(), domaintest.Observed(160))
	copied := *sampling(t, state)
	quiet = 170
	copied.QuietSince = &quiet
	invalid(&copied)
}

func TestFirstStillSampleCorroboratesQuietAtLastMovingCapture(t *testing.T) {
	state, _ := feed(t, domaintest.State(), domaintest.Observed(160, moved(damage())))
	for at, want := range map[model.MonotonicNS]bool{183: false, 184: true, 185: true} {
		_, result := feed(t, state, domaintest.Observed(at))
		if _, got := result.(settle.SettledOutcome); got != want {
			t.Errorf("at %d: settled %v, want %v", at, got, want)
		}
	}
}

func TestTornFinalSamplePreservesRecentMotion(t *testing.T) {
	for moveAt, recent := range map[model.MonotonicNS]bool{175: false, 176: true, 199: true} {
		moving := domaintest.Observed(moveAt, moved(damage()))
		state, _ := feed(t, domaintest.State(), moving)
		_, result := advance(t, state, sample(domaintest.Budget().Deadline, missing(200)))
		var want settle.Decision = settle.EvidenceUnavailableOutcome{}
		if recent {
			want = settle.MovingAtDeadlineOutcome{LastMoving: moving}
		}
		equal(t, result, want)
	}
}

func TestSmallPersistentLoopsSettleWhileMigratingMotionDoesNot(t *testing.T) {
	rng := domaintest.Rand(840)
	policy := settle.LoopPolicy{MaxShare: 0.12, Hold: 48}
	geometry := domaintest.Geometry()
	for range 96 {
		size := rng.Int64N(27) + 2
		first := model.Rect{Width: size, Height: size, Space: model.SpaceDisplay}
		near := first
		near.X, near.Y = rng.Int64N(12), rng.Int64N(10)
		far := first
		far.X, far.Y = geometry.Width-size, geometry.Height-size
		for _, other := range []struct {
			rect    model.Rect
			settles bool
		}{{near, true}, {far, false}} {
			initial := domaintest.State()
			initial.Loop = &policy
			var state settle.State = initial
			for i, at := range []model.MonotonicNS{112, 124, 136, 148, 160, 172, 184, 200} {
				r := first
				if i%2 == 1 {
					r = other.rect
				}
				state, _ = feed(t, state, domaintest.Observed(at, moved(r)))
				if _, sampling := state.(*settle.SamplingState); !sampling {
					break
				}
			}
			outcome, ok := state.(settle.SettledOutcome)
			if ok != other.settles {
				t.Fatalf("size %d other %+v: %#v", size, other.rect, state)
			}
			if ok && outcome.LocalizedMotion == nil {
				t.Fatal("settled loop without its region")
			}
			if _, moving := state.(settle.MovingAtDeadlineOutcome); !ok && !moving {
				t.Fatalf("migrating motion ended %#v", state)
			}
		}
	}
}

func TestCaretBlinksSurviveTornReadsAndOutsideMotionResetsHold(t *testing.T) {
	state := domaintest.State()
	state.Windows = settle.Windows{Interval: model.HostDurationNS(50 * ms), Quiet: model.HostDurationNS(250 * ms),
		Unchanged: model.HostDurationNS(700 * ms)}
	state.Budget = model.Budget{Deadline: 2500 * ms}
	state.Loop = &settle.LoopPolicy{MaxShare: 0.12, Hold: model.HostDurationNS(1000 * ms)}
	geometry := domaintest.Geometry()
	full := model.Rect{Width: geometry.Width, Height: geometry.Height, Space: model.SpaceDisplay}
	rng := domaintest.Rand(851)
	d := damage()
	for range 64 {
		start := model.MonotonicNS(rng.Int64N(25) + 100)
		initial, _ := feed(t, state, domaintest.Observed(start*ms, moved(d)))
		initial, _ = advance(t, initial, sample((start+250)*ms, missing((start+250)*ms)))
		moving := domaintest.Observed((start+500)*ms, moved(d))
		earlier, _ := feed(t, initial, moving)
		earlier, _ = advance(t, earlier, sample((start+750)*ms, missing((start+750)*ms)))
		atHold := domaintest.Observed((start+1000)*ms, moved(d))
		_, decision := feed(t, earlier, atHold)
		equal(t, decision, settled(atHold, &d))

		outside, _ := feed(t, initial, domaintest.Observed((start+450)*ms, moved(full)))
		inside, _ := feed(t, outside, moving)
		if _, decision := feed(t, inside, atHold); reflect.TypeOf(decision) != reflect.TypeOf(settle.ObserveAt{}) {
			t.Fatalf("outside motion did not reset the hold: %#v", decision)
		}
	}
	inside, _ := feed(t, state, domaintest.Observed(100*ms, moved(d)))
	inside, _ = feed(t, inside, domaintest.Observed(950*ms, moved(d)))
	still := domaintest.Observed(1100 * ms)
	_, decision := feed(t, inside, still)
	equal(t, decision, settled(still, &d))
}

func TestAsyncCaptureClampsLocalizedAnchorToObservation(t *testing.T) {
	initial := domaintest.State()
	initial.Loop = &settle.LoopPolicy{MaxShare: 0.12, Hold: 24}
	state, _ := advance(t, initial, sample(150, nil))
	captured := domaintest.Observed(140, moved(damage()))
	state, _ = advance(t, state, sample(155, *captured))
	equal(t, sampling(t, state).Localized,
		&settle.LocalizedMotion{Region: damage(), Since: captured.Sample.At, Last: captured.Sample.At})
}

func TestSparseTilesKeepLocalizedMotionEvenWithWideBounds(t *testing.T) {
	initial := domaintest.State()
	initial.Loop = &settle.LoopPolicy{MaxShare: 0.12, Hold: 24}
	region := model.Rect{Width: 402, Height: 874, Space: model.SpaceDisplay}
	var state settle.State = initial
	var last *model.Presented
	for _, at := range []model.MonotonicNS{112, 124, 136} {
		sparse, err := model.NewTileDamage([]int64{0, 71}, 72)
		if err != nil {
			t.Fatal(err)
		}
		last = domaintest.Observed(at, model.PixelDiff{Changed: &region, TileDamage: &sparse})
		state, _ = feed(t, state, last)
	}
	equal(t, state, settled(last, &region))
}

// TestAdversarialSampleSequencesNeverProveSettlement is the "no settlement from a stale observation" property:
// missing, stale, accessibility-only, pre-receipt, other-epoch, other-device, other-generation and future-stamped
// samples never settle, every decision lies in (now, deadline], and the wait ends EvidenceUnavailable.
func TestAdversarialSampleSequencesNeverProveSettlement(t *testing.T) {
	rng := domaintest.Rand(832)
	session := domaintest.Session()
	d := damage()
	for range 128 {
		var state settle.State = domaintest.State()
		now := domaintest.Receipt().At
		for range 12 {
			now += model.MonotonicNS(rng.Int64N(7) + 1)
			previous := *domaintest.Observed(now)
			var observation model.Observation
			switch rng.IntN(8) {
			case 0:
				observation = model.Missing{Sample: previous.Sample}
			case 1:
				observation = model.Stale{Sample: previous.Sample}
			case 2:
				observation = model.AXOnly{Sample: previous.Sample,
					Evidence: model.AX{TargetPresent: true, Hit: true, Frame: &d, StableReads: 3}}
			case 3:
				previous.PresentedAt = model.MonotonicNS(rng.Int64N(int64(domaintest.Receipt().At) + 1))
				observation = previous
			case 4:
				previous.Sample.AppEpoch = 3
				observation = previous
			case 5:
				previous.Sample.Session = model.SessionKey{DeviceID: "d2", Generation: 3}
				observation = previous
			case 6:
				generation := model.Generation(2)
				if rng.IntN(2) == 1 {
					generation = 4
				}
				previous.Sample.Session = model.SessionKey{DeviceID: session.DeviceID, Generation: generation}
				observation = previous
			default:
				observation = *domaintest.Observed(now + 1)
			}
			var decision settle.Decision
			state, decision = advance(t, state, sample(now, observation))
			at, ok := decision.(settle.ObserveAt)
			if !ok || at.At <= now || at.At > domaintest.Budget().Deadline {
				t.Fatalf("decision %#v at %d", decision, now)
			}
		}
		final, result := advance(t, state, sample(domaintest.Budget().Deadline, nil))
		equal(t, result, settle.EvidenceUnavailableOutcome{})
		_, _, err := domaintest.Feed(final, domaintest.Observed(201))
		illegal(t, err)
	}
}

func TestBackwardHostTimeIsRefused(t *testing.T) {
	state, _ := feed(t, domaintest.State(), domaintest.Observed(170))
	_, _, err := domaintest.Feed(state, domaintest.Observed(169))
	illegal(t, err)
}

// TestQuietFrameNeverReroutesQueuedInput is the "a quiet frame never authorizes a resend" property at the settle
// level: a queued receipt ends NotDelivered on the first event, whatever the frame shows, and nothing follows.
func TestQuietFrameNeverReroutesQueuedInput(t *testing.T) {
	queued := domaintest.Queued()
	queued.RequestID = "queued"
	initial := domaintest.State()
	initial.Receipt = queued
	state, decision := feed(t, initial, domaintest.Observed(170))
	equal(t, state, settle.NotDeliveredOutcome{Receipt: queued})
	equal(t, decision, settle.NotDeliveredOutcome{Receipt: queued})
	_, _, err := domaintest.Feed(state, domaintest.Observed(200))
	illegal(t, err)
	// Quiet evidence of every kind still does not settle a queued receipt.
	for _, evidence := range [][]model.Evidence{{domaintest.Still()}, {model.LayerHash{Value: "x", Pinned: true}},
		{model.Activity{Count: 1}}} {
		_, decision := feed(t, initial, domaintest.Observed(150, evidence...))
		equal(t, decision, settle.NotDeliveredOutcome{Receipt: queued})
	}
}

func TestSettleMatrix(t *testing.T) {
	first, _ := feed(t, domaintest.State(), domaintest.Observed(176))
	final := domaintest.Observed(200)
	d := damage()
	moving := domaintest.Observed(200, moved(d))
	different := model.SessionKey{DeviceID: domaintest.Session().DeviceID, Generation: domaintest.Session().Generation + 1}
	mismatch := settle.SessionChanged{At: domaintest.Receipt().At, Session: different, AppEpoch: 2}
	loopState := domaintest.State()
	loopState.Loop = &settle.LoopPolicy{MaxShare: 0.12, Hold: 20}
	loop, _ := feed(t, loopState, domaintest.Observed(180, moved(d)))
	queuedState := domaintest.State()
	queuedState.Receipt = domaintest.Queued()
	type row struct {
		state settle.State
		event settle.Event
		want  settle.Decision
	}
	cases := map[settle.Signal]row{
		settle.LocalizedLoop:     {loop, sample(200, *moving), settled(moving, &d)},
		settle.Continue:          {domaintest.State(), sample(domaintest.Receipt().At, nil), settle.ObserveAt{At: 112}},
		settle.QuietWindow:       {first, sample(200, *final), settled(final, nil)},
		settle.DeadlineMoving:    {domaintest.State(), sample(200, *moving), settle.MovingAtDeadlineOutcome{LastMoving: moving}},
		settle.DeadlineUncertain: {domaintest.State(), sample(domaintest.Budget().Deadline, nil), settle.EvidenceUnavailableOutcome{}},
		settle.QueuedReceipt:     {queuedState, sample(domaintest.Receipt().At, nil), settle.NotDeliveredOutcome{Receipt: domaintest.Queued()}},
		settle.NewGeneration:     {domaintest.State(), mismatch, settle.InvalidatedOutcome{Session: different, AppEpoch: 2}},
	}
	signals := map[settle.Signal]bool{}
	for _, r := range settle.Table().Rows() {
		signals[r.On] = true
	}
	if len(signals) != len(cases) {
		t.Fatalf("table signals %v, cases %d", signals, len(cases))
	}
	for signal, c := range cases {
		if !signals[signal] {
			t.Fatalf("signal %s is not in the table", signal)
		}
		after, decision := advance(t, c.state, c.event)
		equal(t, decision, c.want)
		if _, observe := decision.(settle.ObserveAt); observe {
			if _, sampling := after.(*settle.SamplingState); !sampling {
				t.Fatalf("%s: continue left %#v", signal, after)
			}
			continue
		}
		equal(t, after, c.want)
		for _, other := range cases {
			_, _, err := settle.Advance(after, other.event)
			illegal(t, err)
		}
	}
	if err := settle.Table().Err(); err != nil {
		t.Fatal(err)
	}
}
