//go:build linux

package hostfacts

import (
	"context"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/pyruntime"
	"frostline/ports"
)

// standingShot takes a native-scale picture of a device that stands still. Its display host renders only when the runner that
// holds the clock asks for it, so the picture is asked for and the held moment rendered once more, at the same time: the runner
// waits for the request to be there. A render that failed ends the wait for the picture, and says why there is none.
func standingShot(call context.Context, render func(context.Context) *ports.ClockFault, shot func(context.Context) (ctrl.Capture, error)) (ctrl.Capture, error) {
	ctx, stop := context.WithCancel(call)
	defer stop()
	rendered := make(chan *ports.ClockFault, 1)
	go func() {
		fault := render(ctx)
		if fault != nil {
			stop()
		}
		rendered <- fault
	}()
	capture, err := shot(ctx)
	if err == nil {
		<-rendered // its command is over: the next step finds the runner free
		return capture, nil
	}
	renderFailed := ctx.Err() != nil && call.Err() == nil // it ended the wait for the picture
	stop()                                                // nobody waits for a render of a picture that will not come
	if fault := <-rendered; fault != nil && renderFailed {
		return ctrl.Capture{}, fault
	}
	return ctrl.Capture{}, err
}

// renderHeld has the runner that holds this device's clock render the held moment once more.
func (s *ObservationSession) renderHeld(ctx context.Context) *ports.ClockFault {
	wait := func(ctx context.Context, d time.Duration) error {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(d):
			return nil
		}
	}
	clock := pyruntime.NewClock(pyruntime.NewFolder(s.session.Control(s.uid), nil), ports.Waiter{Now: time.Now, Wait: wait}, "")
	defer clock.Close()
	held, ok := clock.Hold()
	if !ok {
		return nil // it was let go meanwhile: the picture is rendered as on any live device
	}
	return clock.Render(ctx, held)
}
