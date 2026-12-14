package observeverbs

import (
	"context"
	"encoding/json"
	"errors"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device lock` and `device unlock` (STEAL-4 P4): the side button's lock and the unlock after it. There is no SpringBoard and no
// lock screen. A lock is what an app sees of one on a simulator: the app's observer sets and posts SpringBoard's lock notify names
// (com.apple.springboard.lockstate and hasBlankedScreen to 1, then lockcomplete), and the scene goes to the background through
// `device home`'s path (sceneWillResignActive, didEnterBackground). The core records the lock on that background request, so
// look, wait, expect, every input, `device home` and `device foreground` refuse with "device unlock" until it, and `device list`
// marks the device locked. An unlock posts the names at 0 and brings the app back when it was in the foreground before the lock.
// Like `device home`, the app is not suspended, and data protection is not modelled (isProtectedDataAvailable stays YES, as on a
// Mac simulator).

const unlockNext = "frostline device unlock"

// Locked says `device lock` holds the device's app out of sight, for `device list`. A device whose observer cannot be opened is
// not locked.
func (v *Verbs) Locked(ctx context.Context, device string) bool {
	obs, err := v.Open(ctx, model.DeviceID(device))
	return err == nil && obs.Scene(ctx) == ports.SceneLocked
}

// lockedFailure refuses a call on a locked device; what says what could not be done.
func lockedFailure(what string) *service.Failure {
	return fail("busy", "The device is locked (device lock): "+what+".").With("why", encode("locked")).With("next", encode(unlockNext))
}

// lock locks the device: the lock notifications, then the app to the background, then the record.
func (v *Verbs) lock(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device lock")
	if _, ok := service.TypedArguments(c.Args).(*schema.DeviceLockArgs); !ok {
		return r.failed(fail("usage", "invalid device lock arguments")), nil
	}
	device, refused, ok := v.sceneDevice(ctx, c, r, "device lock")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	hold := device.Scene(ctx)
	out := newObject().set("ok", true).set("locked", true)
	if hold == ports.SceneLocked {
		return r.finish(out.set("already", true).set("next", unlockNext)), nil
	}
	if f := lockState(ctx, device, true); f != nil { // an observer without the lock path refuses before the scene moves
		return r.failed(f), nil
	}
	shown := hold == ports.SceneShown
	if shown {
		if f := setScene(ctx, device, false); f != nil {
			back, cancel := context.WithTimeout(context.WithoutCancel(ctx), toolWait)
			defer cancel()
			_ = lockState(back, device, false) // the app was told it locked: tell it the lock is over
			return r.failed(f), nil
		}
	}
	if err := device.MarkLocked(ctx, shown); err != nil {
		back, cancel := context.WithTimeout(context.WithoutCancel(ctx), toolWait)
		defer cancel()
		_ = lockState(back, device, false) // no record holds the lock, so the app must not think it is locked (SEC F1)
		f := fail("device-failed", "The app is in the background, but the lock could not be recorded and the app was told the device unlocked: "+
			err.Error()+".")
		if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
			f = fail("timeout", "device lock was cut off after the app went to the background; the lock was not recorded.")
		}
		return r.failed(f.With("next", encode(foregroundNext))), nil
	}
	return r.finish(out.set("background", true).set("next", unlockNext)), nil
}

// unlock ends the lock: the record goes, the notifications say unlocked, and an app that was in the foreground before the lock
// comes back. Unlocking a device that is not locked leaves it as it is.
func (v *Verbs) unlock(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device unlock")
	if _, ok := service.TypedArguments(c.Args).(*schema.DeviceUnlockArgs); !ok {
		return r.failed(fail("usage", "invalid device unlock arguments")), nil
	}
	device, refused, ok := v.sceneDevice(ctx, c, r, "device unlock")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	out := newObject().set("ok", true).set("locked", false)
	if device.Scene(ctx) != ports.SceneLocked {
		return r.finish(out.set("already", true)), nil
	}
	shown, err := device.ClearLock(ctx)
	if err != nil {
		return r.failed(readFailure(err).With("next", encode(unlockNext))), nil
	}
	if f := lockState(ctx, device, false); f != nil {
		return r.failed(f.With("next", encode(foregroundNext))), nil
	}
	if !shown { // locked from `device home`: an unlock goes back to where the lock found it
		return r.finish(out.set("background", true).set("next", foregroundNext)), nil
	}
	returned, f := foregroundAndWait(ctx, r.clock, device)
	if f != nil {
		return r.failed(f), nil
	}
	return r.finish(out.set("foreground", true).set("frame_returned", returned)), nil
}

// lockState asks the app's observer to set and post SpringBoard's lock notify names.
func lockState(ctx context.Context, device ports.URLDevice, locked bool) *service.Failure {
	argument := "0"
	if locked {
		argument = "1"
	}
	reply, err := device.Ask(ctx, "lockstate", argument, toolWait, true)
	if err != nil {
		return readFailure(err)
	}
	var answer struct {
		Status string `json:"status"`
	}
	if json.Unmarshal(reply, &answer) != nil {
		return fail("unsupported", "The app's observer did not answer the lock notifications.").With("next", encode(oldKitNext))
	}
	switch answer.Status {
	case "ok":
		return nil
	case "notify-failed":
		return fail("device-failed", "The device's notification center refused the lock notifications.").
			With("next", encode("frostline autopsy"))
	}
	return fail("unsupported", "The app's observer has no lock path.").With("next", encode(oldKitNext))
}
