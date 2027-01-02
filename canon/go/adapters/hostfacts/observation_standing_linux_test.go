package hostfacts

import (
	"context"
	"errors"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/ports"
)

// The picture of a held screen needs both halves at once: somebody who asks for it and a runner that renders the moment again.
func TestAHeldScreensPictureIsAskedForWhileItIsRenderedAgain(t *testing.T) {
	asked, rendered, ended := make(chan struct{}), make(chan struct{}), false
	got, err := standingShot(t.Context(), func(context.Context) *ports.ClockFault {
		<-asked
		close(rendered)
		ended = true
		return nil
	}, func(context.Context) (ctrl.Capture, error) {
		close(asked)
		<-rendered
		return ctrl.Capture{Receipt: ctrl.CaptureReceipt{Scale: 3}}, nil
	})
	if err != nil || got.Receipt.Scale != 3 || !ended {
		t.Fatalf("%+v, %v, the render's command ended: %v", got.Receipt, err, ended)
	}
}

func TestARenderThatFailedEndsTheWaitAndSaysWhy(t *testing.T) {
	busy := &ports.ClockFault{Kind: "busy", Message: "a take holds this clock"}
	_, err := standingShot(t.Context(), func(context.Context) *ports.ClockFault { return busy }, func(ctx context.Context) (ctrl.Capture, error) {
		<-ctx.Done()
		return ctrl.Capture{}, ctx.Err()
	})
	var fault *ports.ClockFault
	if !errors.As(err, &fault) || fault != busy {
		t.Fatalf("got %v", err)
	}
}

func TestAPictureThatFailedKeepsItsOwnReasonAndEndsTheRender(t *testing.T) {
	gone := errors.New("the device is switching generations")
	_, err := standingShot(t.Context(), func(ctx context.Context) *ports.ClockFault {
		<-ctx.Done()
		return &ports.ClockFault{Kind: "timeout", Message: "the call ended"}
	}, func(context.Context) (ctrl.Capture, error) { return ctrl.Capture{}, gone })
	if !errors.Is(err, gone) {
		t.Fatalf("got %v", err)
	}
}
