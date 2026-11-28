package main

import (
	"context"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
	"frostline/schema"
)

// A look reads the screen twice: the accessibility tree and a fresh frame. When it is sure to want the frame, the frame is
// taken while the tree is read. One after the other the two waits were most of a look (the #1461 A/B, 11-28: 25 ms of
// tree, then about as long for the frame).

// lookWantsPixels reports whether a look reads pixels whatever the tree says. Without it, only a screen with fewer than
// two labels does.
func lookWantsPixels(args *schema.LookArgs) bool {
	return args.Zoom != nil || lookFlag(args.Image) || lookFlag(args.InlinePng) || lookFlag(args.BrokerFrame)
}

func lookCaptureOptions() ctrl.CaptureOptions { return ctrl.CaptureOptions{TimeoutMS: 500} }

// earlyCapture is a lookCaptureSession whose frame is already being taken. wait must be called before the look ends.
type earlyCapture struct {
	lookCaptureSession
	err         error
	done        chan struct{}
	frame       ctrl.Capture
	orientation model.Orientation // the screen's, read just before the frame was asked for
}

func captureEarly(ctx context.Context, session lookCaptureSession) *earlyCapture {
	early := &earlyCapture{lookCaptureSession: session, done: make(chan struct{})}
	go func() {
		defer close(early.done)
		if early.orientation, early.err = session.Orientation(ctx); early.err != nil {
			return
		}
		early.frame, early.err = session.Capture(ctx, lookCaptureOptions())
	}()
	return early
}

func (e *earlyCapture) wait() { <-e.done }

// Capture returns the frame taken early.
func (e *earlyCapture) Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error) {
	e.wait()
	return e.frame, e.err
}

// turned reports whether the screen was another way up when the frame was asked for than orient, which the tree was read
// in: the frame and the tree are then not of the same screen.
func (e *earlyCapture) turned(orient model.Orientation) bool {
	e.wait()
	return e.err == nil && e.orientation != orient
}
