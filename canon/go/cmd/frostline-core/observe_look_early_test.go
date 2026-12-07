package main

import (
	"context"
	"errors"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
)

type gatedCapture struct {
	asked   chan struct{}
	release chan struct{}
	err     error
}

func (g *gatedCapture) Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error) {
	close(g.asked)
	<-g.release
	return ctrl.Capture{}, g.err
}

func (*gatedCapture) Orientation(context.Context) (model.Orientation, error) {
	return model.LandscapeRight, nil
}

func (*gatedCapture) LookHistoryKey() string { return "k" }

// The frame is asked for before the look comes to its pixels, the look gets that frame's outcome, and a screen that was
// another way up when it was asked for is told apart.
func TestTheFrameIsTakenWhileTheTreeIsRead(t *testing.T) {
	t.Parallel()
	failed := errors.New("no frame")
	session := &gatedCapture{asked: make(chan struct{}), release: make(chan struct{}), err: failed}
	early := captureEarly(t.Context(), session)
	<-session.asked // nothing has called early.Capture yet
	close(session.release)
	if _, err := early.Capture(t.Context(), lookCaptureOptions()); !errors.Is(err, failed) {
		t.Fatalf("capture error %v", err)
	}
	if early.turned(model.Portrait) {
		t.Error("a failed capture reports its own error, not a turned screen")
	}
	session = &gatedCapture{asked: make(chan struct{}), release: make(chan struct{})}
	close(session.release)
	early = captureEarly(t.Context(), session)
	if !early.turned(model.Portrait) || early.turned(model.LandscapeRight) {
		t.Error("the orientation before the capture is not compared with the tree's")
	}
}

type optionsCapture struct{ asked ctrl.CaptureOptions }

func (o *optionsCapture) Capture(_ context.Context, opts ctrl.CaptureOptions) (ctrl.Capture, error) {
	o.asked = opts
	return ctrl.Capture{}, nil
}

func (*optionsCapture) Orientation(context.Context) (model.Orientation, error) {
	return model.Portrait, nil
}

func (*optionsCapture) LookHistoryKey() string { return "k" }

// A look waits for its frame as long as a screenshot does. With 500 ms, about 1 in 600 looks at 16 active devices on 8 shared
// CPUs reported a timeout while DisplayHost was still drawing the frame (density-2x-d, 12-07).
func TestALookWaitsForItsFrameAsLongAsAScreenshot(t *testing.T) {
	t.Parallel()
	session := &optionsCapture{}
	captureEarly(t.Context(), session).wait()
	if session.asked.TimeoutMS != 5000 { // screenshot's frame wait (observe_screenshot.go)
		t.Fatalf("look frame wait %d ms, want a screenshot's 5000", session.asked.TimeoutMS)
	}
}
