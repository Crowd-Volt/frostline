package ports

import (
	"context"
	"encoding/json"
	"time"
)

// AppEnd is how a device's app ended, as far as it is known.
type AppEnd struct {
	// Record is the supervisor's account of it (the session's app_exit), nil while it has not written one.
	Record json.RawMessage
	PID    int64
}

// AppLife is the life of the app a call was opened on. The app answers for its own screen: once it is gone nobody does, and whoever
// still waits for an answer waits out all of its time.
type AppLife interface {
	// While is ctx until that app has ended while its session stays up. An app that is only slow ends nothing, and neither does a
	// restart: who still looks at the launch before it hears of that from the device, as ever. stop ends the watch; it is called on
	// every path.
	While(ctx context.Context) (watched context.Context, stop func())
	// End says that the app has ended while its session stayed up, and how: for the supervisor's account it waits at most wait. ok is
	// false while the app runs, and when another launch or none has its place.
	End(ctx context.Context, wait time.Duration) (end AppEnd, ok bool)
}

// AppIsGone says that While ended watched because of the app, not because ctx, which it was made from, has ended.
func AppIsGone(ctx, watched context.Context) bool { return watched.Err() != nil && ctx.Err() == nil }

// EndAccountWait is how long an answer that an app has ended waits for the supervisor's account of it: the process is gone a moment
// before its exit status or signal is written down. MEASURED 2026-12-25, a small app: the tap that ended it answered, with that account,
// 0.24 s after an exit had begun and 0.2 s after a crash, half of that for the core. A large app's core takes longer; the answer then
// says only that the app ended.
const EndAccountWait = 700 * time.Millisecond
