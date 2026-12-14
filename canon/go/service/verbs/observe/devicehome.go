package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strconv"
	"syscall"
	"time"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device home` and `device foreground` (DESIGN-device-tools 1.1): SpringBoard's half of the Home button. There is no home
// screen; the display host sends the app's scene to foreground NO and drops its RunningBoard visibility (C106), and UIKit moves
// the app to the background (sceneWillResignActive, didEnterBackground: React Native's AppState "background"). `device
// foreground` is the reverse. The app is never suspended: its timers and sockets keep running, unlike on iOS.

const (
	// homeForMax is the longest --for: the call holds its device for it, within the verb's deadline.
	homeForMax = 120
	// sceneWait is how long the display host may take to answer a scene request.
	sceneWait = 5 * time.Second
	// frameReturnWait is how long `device foreground` waits for the app's next frame.
	frameReturnWait = 3 * time.Second
	// keyWindowWait is how long the app may take to make a window of its returning scene key: a frame can be presented before
	// UIKit moves the scene out of the background (MEASURED 4.38.36: 2 of 12 returns inside a flow answered no key window).
	keyWindowWait = 2 * time.Second
	keyWindowPoll = 50 * time.Millisecond
	// cutOffReturn bounds bringing the app back after a cut-off `home --for`: the call's own context is over by then.
	cutOffReturn = sceneWait + frameReturnWait + keyWindowWait + toolWait

	foregroundNext = "frostline device foreground"
)

// home sends the app to the background; with --for SECONDS it brings it back after that long.
func (v *Verbs) home(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device home")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceHomeArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device home arguments")), nil
	}
	hold := time.Duration(0)
	if args.Seconds != nil {
		seconds := *args.Seconds
		if seconds <= 0 || seconds > homeForMax {
			return r.failed(fail("usage", "--for takes more than 0 and at most "+strconv.Itoa(homeForMax)+" seconds").
				With("next", encode("frostline device home --for 3"))), nil
		}
		hold = time.Duration(seconds * float64(time.Second))
	}
	device, refused, ok := v.sceneDevice(ctx, c, r, "device home")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	if device.Scene(ctx) == ports.SceneLocked {
		return r.failed(lockedFailure("there is no Home to go to until it is unlocked")), nil
	}
	if f := setScene(ctx, device, false); f != nil {
		return r.failed(f), nil
	}
	out := newObject().set("ok", true).set("background", true)
	if hold == 0 {
		return r.finish(out.set("next", foregroundNext)), nil
	}
	timer := time.NewTimer(hold)
	defer timer.Stop()
	select {
	case <-ctx.Done(): // Ctrl-C, an MCP or Code Mode cancel, --deadline
		return r.failed(homeCutOff(ctx, r.clock, device)), nil
	case <-timer.C:
	}
	returned, f := foregroundAndWait(ctx, r.clock, device)
	if f != nil {
		return r.failed(f), nil
	}
	return r.finish(out.set("for_s", hold.Seconds()).set("foreground", true).set("frame_returned", returned)), nil
}

// foreground brings the app back from `device home`. Bringing back an app that is in the foreground leaves it there.
func (v *Verbs) foreground(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device foreground")
	if _, ok := service.TypedArguments(c.Args).(*schema.DeviceForegroundArgs); !ok {
		return r.failed(fail("usage", "invalid device foreground arguments")), nil
	}
	device, refused, ok := v.sceneDevice(ctx, c, r, "device foreground")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	if device.Scene(ctx) == ports.SceneLocked {
		return r.failed(lockedFailure("the app comes back with device unlock")), nil
	}
	returned, f := foregroundAndWait(ctx, r.clock, device)
	if f != nil {
		return r.failed(f), nil
	}
	return r.finish(newObject().set("ok", true).set("foreground", true).set("frame_returned", returned)), nil
}

// sceneDevice opens the caller's device for a scene request; an app that exited has no scene to move.
func (v *Verbs) sceneDevice(ctx context.Context, c *service.Request, r *run, name string) (ports.URLDevice, service.Reply, bool) {
	device, refused, ok := v.openedURL(ctx, c, r, name)
	if !ok {
		return nil, refused, false
	}
	if exited, reason := device.AppExited(ctx); exited {
		session := device.Session()
		device.Close()
		return nil, r.failed(urlAppGone(&session, reason)), false
	}
	return device, service.Reply{}, true
}

// homeCutOff brings the app back after a cut-off `home --for`, its input retargeted as on any return. foregroundAndWait runs on
// a bound of its own, so the call's own context being over does not stop it. Whatever stops it, the answer names the way back.
func homeCutOff(ctx context.Context, clock Clock, device ports.URLDevice) *service.Failure {
	if _, f := foregroundAndWait(ctx, clock, device); f != nil {
		return fail("timeout", "device home --for was cut off, and bringing the app back failed: "+f.Message).
			With("next", encode(foregroundNext))
	}
	return fail("timeout", "device home --for was cut off; the app was brought back").With("next", encode(foregroundNext))
}

// foregroundAndWait brings the app back and says whether it presented a frame within frameReturnWait. It runs detached from
// the caller's context, within cutOffReturn: a cancel once the scene request is out would leave the app in the foreground with
// its input on the window it had before, taking taps silently. Once the scene is back the input is retargeted whatever the
// frame wait says. Every failure once the request may be out names the way back.
func foregroundAndWait(ctx context.Context, clock Clock, device ports.URLDevice) (bool, *service.Failure) {
	back, cancel := context.WithTimeout(context.WithoutCancel(ctx), cutOffReturn)
	defer cancel()
	before, known := device.Presented(back)
	if f := setScene(back, device, true); f != nil {
		return false, f
	}
	waitErr := device.AwaitPresent(back, before.Count, frameReturnWait)
	if f := retargetInput(back, clock, device); f != nil {
		return false, f.With("next", encode(foregroundNext))
	}
	if waitErr != nil {
		return false, readFailure(waitErr).With("next", encode(foregroundNext))
	}
	after, ok := device.Presented(back)
	return ok && (!known || after.Count > before.Count), nil
}

// retargetInput asks the app for the context its key window draws in now and points the device's input at it. Without it the
// app is back but taps go to the context it had before `device home`. An app with no key window yet is asked again, for up
// to keyWindowWait.
func retargetInput(ctx context.Context, clock Clock, device ports.URLDevice) *service.Failure {
	var answer struct {
		Status  string `json:"status"`
		Context uint32 `json:"context"`
	}
	until := clock.Now().Add(keyWindowWait)
	for {
		reply, err := device.Ask(ctx, "window-context", "", toolWait, true)
		if err != nil {
			return readFailure(err)
		}
		answer.Status, answer.Context = "", 0
		if json.Unmarshal(reply, &answer) == nil && answer.Status == "ok" && answer.Context != 0 {
			break
		}
		if answer.Status != "none" || !clock.Now().Before(until) || clock.Wait(ctx, keyWindowPoll) != nil {
			return fail("device-failed", "The app is back, but it named no window for input to go to.")
		}
	}
	if err := device.RetargetInput(ctx, answer.Context); err != nil {
		return fail("device-failed", "The app is back, but its input could not be pointed at its window: "+err.Error())
	}
	return nil
}

// setScene asks the display host for the scene's foreground state and judges its answer.
func setScene(ctx context.Context, device ports.URLDevice, foreground bool) *service.Failure {
	state, err := device.SetForeground(ctx, foreground, sceneWait)
	if err != nil {
		if ctx.Err() != nil { // cut off with the request maybe out: the scene may have moved, or may yet
			where := "the background"
			if foreground {
				where = "the foreground"
			}
			return fail("timeout", "The scene request was cut off before the display host answered; the app may be in "+where+".").
				With("next", encode(foregroundNext))
		}
		var read *ports.ReadError
		if errors.As(err, &read) && read.Kind == ports.ReadTimedOut { // a kit before the follower never answers
			return fail("unsupported", "The device's display host did not answer the scene request.").With("next", encode(oldKitNext))
		}
		return readFailure(err).With("next", encode(foregroundNext)) // the request may be out
	}
	switch state.Errno {
	case 0:
		return nil
	case int(syscall.ENOSYS):
		return fail("unsupported", "This device's display host has no Home path.").With("next", encode(oldKitNext))
	case int(syscall.EAGAIN):
		return fail("device-failed", "The app's scene is not up yet.").With("next", encode("frostline wait --still   (then try again)"))
	}
	return fail("device-failed", "The display host refused the scene update (errno "+strconv.Itoa(state.Errno)+").").
		With("next", encode("frostline autopsy"))
}
