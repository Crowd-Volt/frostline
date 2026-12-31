package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strconv"
	"time"

	"frostline/domain/model"
	"frostline/internal/events"
	"frostline/ports"
)

// LiveBook is the core's store for those that wait for something a session's record says: SessionsChanged is closed at the next
// change to the record at key.
type LiveBook interface {
	StateBook
	SessionsChanged(key string) <-chan struct{}
}

// AppLife is ports.AppLife of the app that Session runs.
type AppLife struct {
	Book    LiveBook
	State   string
	Device  model.DeviceID
	Session ControlSession
	UID     uint32
}

var _ ports.AppLife = (*AppLife)(nil)

// errAppLeft ends a question whose app is gone.
var errAppLeft = errors.New("the app that was asked is not running any more")

// While is ctx, ended with errAppLeft once the session's app has ended. When another launch has its place the watch is over and ends
// nothing.
func (l *AppLife) While(ctx context.Context) (watched context.Context, stop func()) {
	return l.watch(ctx, false)
}

// whileThisLaunch is While for a question to the app itself: whoever has its place has not heard it, so a restart ends it too.
func (l *AppLife) whileThisLaunch(ctx context.Context) (watched context.Context, stop func()) {
	return l.watch(ctx, true)
}

func (l *AppLife) watch(ctx context.Context, restart bool) (watched context.Context, stop func()) {
	watched, end := context.WithCancelCause(ctx)
	done := make(chan struct{})
	go func() {
		defer close(done)
		ended := false
		if l.until(watched, func(looking context.Context) (left bool) {
			left, ended = l.left(looking)
			return left
		}) && (ended || restart) {
			end(errAppLeft)
		}
	}()
	return watched, func() { end(nil); <-done }
}

// End is how the session's app ended; it waits at most wait for the supervisor's account of it. A process that is not there any more
// proves nothing before that account is written, and it comes a moment later.
func (l *AppLife) End(ctx context.Context, wait time.Duration) (end ports.AppEnd, ok bool) {
	exit, ok := l.exit(ctx)
	if wait > 0 && !accountOf(exit) && (ok || l.missing(ctx)) {
		waiting, cancel := context.WithTimeout(ctx, wait)
		defer cancel()
		l.until(waiting, func(looking context.Context) bool {
			if now, ended := l.exit(looking); ended {
				exit, ok = now, true
			}
			return accountOf(exit)
		})
		if ok && !accountOf(exit) && l.takenDown(ctx) {
			return ports.AppEnd{}, false
		}
	}
	if exit.Record != "" {
		end.Record = json.RawMessage(exit.Record)
	}
	end.PID = exit.PID
	return end, ok
}

// accountOf says that the supervisor has written how the app ended, not only that it did.
func accountOf(exit AppExit) bool {
	var record struct {
		Status *int64 `json:"exit_status"`
		Signal string `json:"exit_signal"`
		Killed string `json:"killed_by"`
	}
	return json.Unmarshal([]byte(exit.Record), &record) == nil && (record.Status != nil || record.Signal != "" || record.Killed != "")
}

// until looks at the session until holds says yes, and is false when ctx ended before. It looks again when the session's record
// changes (the supervisor writes there how an app ended) and once when the app's process exits, which is a moment earlier.
func (l *AppLife) until(ctx context.Context, holds func(context.Context) bool) bool {
	exited, unwatch := l.processExit(ctx)
	defer unwatch()
	for {
		changed := l.Book.SessionsChanged(storeKey(string(l.Device))) // taken before the look: a change during it is not missed
		if holds(ctx) {
			return true
		}
		select {
		case <-ctx.Done():
			return false
		case <-changed:
		case <-exited:
			exited = nil // it wakes once: what is still missing then is in the record
		}
	}
}

// processExit is closed when the app's process has exited. The device writes the number, so it only names a candidate: a wrong one
// wakes a look that finds the app running.
func (l *AppLife) processExit(ctx context.Context) (exited <-chan struct{}, stop func()) {
	_, here, ok := appProcessOf(ctx, &l.Session)
	if !ok || here == 0 {
		return nil, func() {}
	}
	return events.ExitChan(int(here))
}

// left says that the session's app does not run any more: it has ended, or the device runs another launch or none. A record that
// cannot be read proves nothing.
func (l *AppLife) left(ctx context.Context) (left, ended bool) {
	current, err := ReadControlSession(ctx, l.State, l.UID, l.Device, l.Book)
	switch {
	case errors.Is(err, ErrNoControlSession):
		return true, false
	case err != nil:
		return false, false
	case !sameLaunch(&current, &l.Session):
		return true, false
	}
	_, ended = ReadAppExit(ctx, &current)
	return ended, ended
}

// exit is the end of the session's app, by the session's record as it is now.
func (l *AppLife) exit(ctx context.Context) (AppExit, bool) {
	current, err := ReadControlSession(ctx, l.State, l.UID, l.Device, l.Book)
	if err != nil || !sameLaunch(&current, &l.Session) {
		return AppExit{}, false
	}
	return ReadAppExit(ctx, &current)
}

// takenDown says that the device's session is over and nobody starts its app again. `down` ends the app a moment before the record says
// so (the parked supervisor's stop): an app that went that way did not end by itself, and nobody will write how.
func (l *AppLife) takenDown(ctx context.Context) bool {
	_, err := ReadControlSession(ctx, l.State, l.UID, l.Device, l.Book)
	var relaunch *RelaunchError
	return errors.Is(err, ErrNoControlSession) && !errors.As(err, &relaunch)
}

// missing says that there is no process of the app's number.
func (l *AppLife) missing(ctx context.Context) bool {
	_, here, ok := appProcessOf(ctx, &l.Session)
	if !ok {
		return false
	}
	_, err := os.Stat("/proc/" + strconv.FormatInt(here, 10))
	return errors.Is(err, os.ErrNotExist)
}

// sameLaunch says that two reads of a session's record are of one launch. How an app ended is written into the record afterwards, and
// that can be after `relaunch` has put the next app in its place: it makes no other launch.
func sameLaunch(now, then *ControlSession) bool {
	rest := *now
	rest.AppExit = then.AppExit
	rest.Geometry = then.Geometry // no record says how the screen is turned (a tap writes it into its own copy) or which of two is lit
	return rest == *then
}
