package tap_test

import (
	"context"
	"testing"
	"time"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
	"frostline/service/tap"
)

// frameDevice is a display that presents its first changed frame at drawsAt (fake clock). Each Observe takes a millisecond and
// shows whether that frame has been presented. Wrapped in waiter, it also answers present_wait.
type frameDevice struct {
	ports.Device
	clock    *fake.Clock
	observed []model.MonotonicNS
	drawsAt  model.MonotonicNS
}

func (d *frameDevice) Observe(ctx context.Context, scope ports.EvidenceRequest, _ model.Budget) (model.Observation, error) {
	if err := d.clock.WaitUntil(ctx, d.clock.Now()+1e6); err != nil {
		return nil, err
	}
	at := d.clock.Now()
	d.observed = append(d.observed, at)
	evidence := model.Evidence(domaintest.Still())
	if at >= d.drawsAt {
		evidence = domaintest.Moved(model.Rect{X: 0, Y: 300, Width: 402, Height: 200, Space: model.SpaceDisplay})
	}
	return model.Presented{Evidence: []model.Evidence{evidence}, PresentedAt: at,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: at, Sequence: model.Sequence(at)}}, nil
}

// count is the display's activity count at the fake clock's time: one present, at drawsAt.
func (d *frameDevice) count() int64 {
	if d.clock.Now() >= d.drawsAt {
		return 2
	}
	return 1
}

// waiter is frameDevice with present_wait: it returns at the frame when the frame comes within the wait.
type waiter struct{ *frameDevice }

func (d waiter) AwaitPresent(ctx context.Context, after uint64, wait time.Duration) (bool, error) {
	if uint64(d.count()) > after { //nolint:gosec // non-negative
		return true, nil
	}
	end := d.clock.Now() + model.MonotonicNS(wait)
	if d.drawsAt <= end {
		return true, d.clock.WaitUntil(ctx, d.drawsAt)
	}
	return false, d.clock.WaitUntil(ctx, end)
}

func firstEffect(t *testing.T, device ports.Device, frames *frameDevice) tap.Result {
	t.Helper()
	receipt := domaintest.Receipt()
	receipt.At = frames.clock.Now()
	call := &tap.Call{Device: device, Recheck: func(context.Context) error { return nil },
		Budget:   model.Budget{Deadline: 1e12},
		Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
		Windows:  settle.Windows{Interval: 67e6, Quiet: 134e6, Unchanged: 700e6},
		Activity: func(context.Context) (model.Activity, bool) { return model.Activity{Count: frames.count()}, true },
		Render:   ports.NoRender}
	runner := tap.New(journal.New(nil, frames.clock), frames.clock)
	result, err := runner.FirstEffect(t.Context(), call, receipt)
	if err != nil {
		t.Fatal(err)
	}
	return result
}

// The first change after an input is sampled at the frame that shows it, not at the settle's next interval (FlowProbe: the
// app's frame lands 20-110 ms after the tap, and the 67 ms interval found it up to a whole interval late).
func TestFirstEffectSamplesAtThePresentedFrame(t *testing.T) {
	start := domaintest.Receipt().At
	frames := &frameDevice{clock: fake.NewClock(start), drawsAt: start + 30e6}
	result := firstEffect(t, waiter{frames}, frames)
	if result.Settlement != settle.Sampling || !result.Changed {
		t.Fatalf("first effect = %v changed %v, want the change", result.Settlement, result.Changed)
	}
	last := frames.observed[len(frames.observed)-1]
	if took := last - frames.drawsAt; took > 2e6 {
		t.Fatalf("the change was sampled %v after its frame, want at once: samples %v", time.Duration(took), frames.observed)
	}
}

// Without present_wait the settle samples on its interval, as before.
func TestFirstEffectWithoutAWaiterSamplesOnItsInterval(t *testing.T) {
	start := domaintest.Receipt().At
	frames := &frameDevice{clock: fake.NewClock(start), drawsAt: start + 30e6}
	result := firstEffect(t, frames, frames)
	if !result.Changed {
		t.Fatal("no change seen")
	}
	if last := frames.observed[len(frames.observed)-1]; last-frames.drawsAt < 30e6 {
		t.Fatalf("sampled %v after the frame, want the next interval", time.Duration(last-frames.drawsAt))
	}
}

// A display that presents nothing still ends its first-change window: the wait for a frame is bounded by the interval.
func TestFirstEffectWithNoFrameEndsItsWindow(t *testing.T) {
	start := domaintest.Receipt().At
	frames := &frameDevice{clock: fake.NewClock(start), drawsAt: start + 10e9}
	result := firstEffect(t, waiter{frames}, frames)
	if result.Changed || result.Settlement == settle.Sampling {
		t.Fatalf("first effect = %v changed %v on a still screen", result.Settlement, result.Changed)
	}
	if n := len(frames.observed); n > 15 {
		t.Fatalf("%d samples in the window, want about one per interval", n)
	}
}
