// Package domaintest holds the shared fixtures of the core v2 tests, ported from the constants of the Python
// test_core_v2_domain module. Every value is returned fresh, so a test can change its copy.
package domaintest

import (
	"math/rand/v2"
	"runtime"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/domain/settle"
)

// Session is SESSION: device d1, generation 3.
func Session() model.SessionKey { return model.SessionKey{DeviceID: "d1", Generation: 3} }

// Snapshot is SNAPSHOT: revision 1, owner "owner", ready, app epoch 2, time scale 8.
func Snapshot() model.Snapshot {
	return model.Snapshot{Revision: 1, Session: Session(), Owner: "owner", Phase: model.PhaseReady, AppEpoch: 2,
		TimeScale: 8}
}

// Receipt is RECEIPT: delivered to epoch 2 for "request" at 100.
func Receipt() model.DeliveredReceipt {
	return model.DeliveredReceipt{Receipt: model.Receipt{Session: Session(), AppEpoch: 2, RequestID: "request", At: 100}}
}

// Queued is a queued receipt with RECEIPT's identity.
func Queued() model.QueuedReceipt { return model.QueuedReceipt{Receipt: Receipt().Receipt} }

// Budget is BUDGET: deadline 200.
func Budget() model.Budget { return model.Budget{Deadline: 200} }

// Args is ARGS: an 80 ms hold at interface point (200, 100), no expectation, settle.
func Args() model.TapArgs {
	return model.TapArgs{Point: model.Point{X: 200, Y: 100, Space: model.SpaceInterface}, Hold: 80,
		Expectation: model.ExpectNothing, Wait: model.WaitSettle}
}

// Geometry is GEOMETRY: 402x874 in landscape right.
func Geometry() model.Geometry {
	return model.Geometry{Width: 402, Height: 874, Orientation: model.LandscapeRight}
}

// Windows is WINDOWS: interval 12, quiet 24, unchanged 36.
func Windows() settle.Windows { return settle.Windows{Interval: 12, Quiet: 24, Unchanged: 36} }

// State is STATE: sampling RECEIPT with BUDGET, WINDOWS and GEOMETRY, at host time 0 like the Python default.
func State() *settle.SamplingState {
	s := settle.NewSampling(Receipt(), Budget(), Windows(), Geometry(), model.ExpectNothing)
	s.LastNow = 0
	return s
}

// Plan is PLAN: ARGS planned for SNAPSHOT in GEOMETRY.
func Plan() model.InputPlan {
	return model.InputPlan{Session: Session(), AppEpoch: 2, Point: model.Point{X: 302, Y: 200, Space: model.SpaceDisplay},
		Hold: 80, Route: model.RouteControl, Wait: model.WaitSettle, Expectation: model.ExpectNothing}
}

// Damage is DAMAGE: a 3x4 display rectangle at (1, 2).
func Damage() model.Rect {
	return model.Rect{X: 1, Y: 2, Width: 3, Height: 4, Space: model.SpaceDisplay}
}

// Still is PixelDiff(None).
func Still() model.PixelDiff { return model.PixelDiff{} }

// Moved is PixelDiff(r).
func Moved(r model.Rect) model.PixelDiff { return model.PixelDiff{Changed: &r} }

// Observed is observed(at, evidence): a presentation captured and drawn at at, sequence at. No evidence means
// PixelDiff(None).
func Observed(at model.MonotonicNS, evidence ...model.Evidence) *model.Presented {
	return ObservedDrawn(at, at, evidence...)
}

// ObservedDrawn is observed(at, evidence, presented_at=drawn).
func ObservedDrawn(at, drawn model.MonotonicNS, evidence ...model.Evidence) *model.Presented {
	if len(evidence) == 0 {
		evidence = []model.Evidence{Still()}
	}
	return &model.Presented{
		Sample:      model.SampleIdentity{Session: Session(), AppEpoch: 2, Sequence: model.Sequence(at), At: at},
		PresentedAt: drawn,
		Evidence:    evidence,
	}
}

// Feed is feed(state, observation): one sample at the observation's capture time.
func Feed(state settle.State, o *model.Presented) (settle.State, settle.Decision, error) {
	return settle.Advance(state, settle.Sample{At: o.Sample.At, Observation: *o})
}

// Rand returns the deterministic generator the property tests use, so a failure replays from its seed.
func Rand(seed uint64) *rand.Rand {
	return rand.New(rand.NewPCG(seed, 0)) //nolint:gosec // seeded on purpose: property tests must be reproducible
}

// NoneStarted fails t if the test ends with more goroutines than it began with. A test the Go gate runs without the race
// detector (canon/go/tools/check.py NORACE_TESTS) calls it first: one that starts goroutines belongs in the race run.
// Under -race (a release check runs every test there) it checks nothing: the test is in the race run. The count is read until
// it settles, up to noneStartedWithin: a goroutine the test's own calls end just after they return is gone by then (2 at the
// start, 3 at the one moment the check looked, 12-12), and fewer is no finding either: a goroutine an earlier test left
// behind may exit meanwhile (4 at the start, 3 at the end, 12-12).
func NoneStarted(t testing.TB) {
	t.Helper()
	if raceDetector {
		return
	}
	before := runtime.NumGoroutine()
	t.Cleanup(func() {
		const step = 5 * time.Millisecond
		after := runtime.NumGoroutine()
		for waited := time.Duration(0); after > before && waited < noneStartedWithin; after = runtime.NumGoroutine() {
			time.Sleep(step)
			waited += step
		}
		if after > before {
			t.Errorf("%d goroutines at the start, still %d %v after the end: this test starts goroutines, so it belongs in the race run",
				before, after, noneStartedWithin)
		}
	})
}

// RaceDetector is true in a test binary built with -race: a test that proves something without it can do less work under it.
func RaceDetector() bool { return raceDetector }

// noneStartedWithin is how long NoneStarted waits for the count to settle.
var noneStartedWithin = 2 * time.Second //nolint:gochecknoglobals // the domaintest test shortens it
