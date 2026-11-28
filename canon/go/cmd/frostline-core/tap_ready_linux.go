package main

import (
	"context"
	"fmt"
	"time"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/ports"
)

// The tap-ready rule of `tap --text`, mirroring Python's _ready_to_tap (frostline_core.py): a tap sent while the screen is still
// being presented is lost. MEASURED on lab 4 (inbox go-core/FROM-W2-tap-r6.md): the welcome screen's Log In, tapped right after
// `up` returned, did not navigate in 20 % of 74 cycles once arming was fast enough to arrive early. So when the display last
// changed less than tapQuiet ago, wait until it has been quiet for tapQuiet (at most tapReadyLimit), then read the target again.
// A text caret's blink does not count as change; a running animation does. Edit-menu, keyboard and callout targets are exempt:
// they may be gone after a wait.
const (
	tapQuiet      = 250 * time.Millisecond
	tapReadyLimit = 2 * time.Second
	tapPoll       = 25 * time.Millisecond
	// A change that fits a box at most blinkThin across and blinkLong long is a caret blink (Python's BLINK_THIN, BLINK_LONG);
	// later damage is the same blink only when it lies inside the first box, give or take blinkSlack (Python's BLINK_SLACK).
	blinkThin  = 4
	blinkLong  = 64
	blinkSlack = 2
)

// quietResult is what a quiet wait found. Waited says it had to wait at all; Quiet says the screen went quiet (false: the limit
// passed first); Wait is how long it waited; LastPresent is how long ago the display last changed when it started (negative when
// unknown).
type quietResult struct {
	Wait        time.Duration
	LastPresent time.Duration
	Waited      bool
	Quiet       bool
	// Pixels says the wait watched the pixels, not the activity record.
	Pixels bool
}

// reading is one look at the display: its activity record and whether QuartzCore reports a running animation.
type reading struct {
	Activity frames.Activity
	Pending  bool
}

// quietWait is Python's _ready_to_tap with flow_settle's activity wait. When the display last changed at least tapQuiet ago, as
// its own record says, there is nothing to wait for. The record's time is the device's, so onHost maps it onto the host clock
// first: after a freeze the device runs behind, and a screen that is changing now would read as old. Otherwise (it changed more
// recently, the record cannot be read, carries no time, or onHost is nil or cannot map it: the device runs at another rate) it
// watches the record for
// tapQuiet of quiet counted from now, for at most tapReadyLimit. Quiet is broken by an advance of the activity count that is not
// the status bar alone, not a caret blink, and is not a single update with no box; an advance of more than one update since the
// last look is always a change, because the record holds only the last update's box. A running animation holds the wait
// unless a caret blink is the only thing moving. A record that cannot be read is a gap and restarts the quiet time.
func quietWait(ctx context.Context, clock ports.Clock, onHost func(model.MonotonicNS) (model.MonotonicNS, bool),
	read func() (reading, error)) (quietResult, error) {
	return quietWatch(ctx, clock, onHost, read, nil)
}

// pixelPoll is how often the pixel watch captures the screen. Each capture asks the app for a frame, so it is slower than the
// activity record's read.
const pixelPoll = 50 * time.Millisecond

// quietWatch is quietWait, which can watch the pixels instead of the activity record. The first read is always the record's
// (the age shortcut costs no capture). When the screen last changed less than tapQuiet ago and pixels is set, the rest of the
// wait reads pixels: the record keeps counting for about two seconds after a touch that drew nothing (MEASURED in taplat r1),
// and a screen that has not changed in 250 ms is quiet whatever the record says. The caller sets pixels only when the last
// input is old enough that a screen that is still can no longer be about to start moving because of it.
func quietWatch(ctx context.Context, clock ports.Clock, onHost func(model.MonotonicNS) (model.MonotonicNS, bool),
	read, pixels func() (reading, error)) (quietResult, error) {
	first, err := read()
	start := clock.Now()
	now := start
	result := quietResult{LastPresent: -1}
	if err == nil && onHost != nil && first.Activity.At > 0 {
		if changed, mapped := onHost(first.Activity.At); mapped {
			age := now - min(changed, now) // a time in the future is no proof of quiet
			result.LastPresent = time.Duration(age)
			if age >= model.MonotonicNS(tapQuiet) {
				return result, nil
			}
		}
	}
	result.Waited = true
	poll := tapPoll
	if pixels != nil {
		read, poll, result.Pixels = pixels, pixelPoll, true
	}
	lastChange := now
	known := err == nil
	count := first.Activity.Evidence.Count
	if pixels != nil {
		count = 0 // the pixel reads count their own changes
	}
	var pendingAt model.MonotonicNS
	pendingSeen, blinkOnly := false, false
	var caret caretMask // the first thin box: the caret's mask, which later blinks must fit
	if err == nil && first.Pending {
		pendingAt, pendingSeen = now, true
	}
	deadline := now + model.MonotonicNS(tapReadyLimit)
	for {
		if err := clock.WaitUntil(ctx, min(now+model.MonotonicNS(poll), deadline)); err != nil {
			result.Wait = time.Duration(clock.Now() - start)
			return result, fmt.Errorf("wait for a quiet screen: %w", err)
		}
		now = clock.Now()
		current, readErr := read()
		switch {
		case readErr != nil:
			known, lastChange = false, now
		case !known || current.Activity.Evidence.Count < count:
			known, count, lastChange = true, current.Activity.Evidence.Count, now // a gap, or a restarted display: quiet starts again
		case current.Activity.Evidence.Count != count:
			jump := current.Activity.Evidence.Count - count
			count = current.Activity.Evidence.Count
			damage := current.Activity.Evidence.Damage
			switch {
			case jump > 1:
				lastChange = now
			case damage == nil || insideStatusRows(damage):
				// no marked region, or only the status bar: not the content
			case caret.blink(damage):
				blinkOnly = true
			default:
				lastChange = now
			}
		}
		if readErr == nil && current.Pending {
			pendingAt, pendingSeen = now, true
		}
		running := pendingSeen && !blinkOnly && now-pendingAt < model.MonotonicNS(tapQuiet)
		if now-lastChange >= model.MonotonicNS(tapQuiet) && !running {
			result.Wait, result.Quiet = time.Duration(now-start), true
			return result, nil
		}
		if now >= deadline {
			result.Wait = time.Duration(now - start)
			return result, nil // a timeout is not fatal: the tap goes
		}
	}
}

// insideStatusRows reports whether a damaged region lies wholly in the status bar's rows.
func insideStatusRows(damage *model.Rect) bool { return damage.Y+damage.Height <= frames.StatusRows }

// caretMask is the box a text caret blinks in. The zero value has no box yet.
type caretMask struct {
	box model.Rect
	set bool
}

// blink is Python's _box_is_loop for a text caret. The first thin box (at most blinkThin by blinkLong) becomes the mask and is a
// blink; later damage is a blink only if it lies inside the mask give or take blinkSlack and the mask grown to hold it is still
// thin and short. Anything else is a change: another thin box elsewhere is another thing blinking or typing, not the caret.
func (m *caretMask) blink(damage *model.Rect) bool {
	if damage == nil {
		return false
	}
	if !m.set {
		if !thinBox(damage.Width, damage.Height) {
			return false
		}
		m.box, m.set = *damage, true
		return true
	}
	b := m.box
	if damage.X < b.X-blinkSlack || damage.Y < b.Y-blinkSlack ||
		damage.X+damage.Width > b.X+b.Width+blinkSlack || damage.Y+damage.Height > b.Y+b.Height+blinkSlack {
		return false
	}
	x0, y0 := min(b.X, damage.X), min(b.Y, damage.Y)
	x1, y1 := max(b.X+b.Width, damage.X+damage.Width), max(b.Y+b.Height, damage.Y+damage.Height)
	if !thinBox(x1-x0, y1-y0) {
		return false
	}
	m.box = model.Rect{X: x0, Y: y0, Width: x1 - x0, Height: y1 - y0, Space: b.Space}
	return true
}

func thinBox(w, h int64) bool {
	thin, long := w, h
	if thin > long {
		thin, long = long, thin
	}
	return thin <= blinkThin && long <= blinkLong
}

// readDisplay reads the activity record and the animation-pending file of a pinned frames directory.
func readDisplay(ctx context.Context, dir *guest.Directory, width, height int64) (reading, error) {
	activity, err := frames.ReadActivity(ctx, dir, width, height)
	if err != nil {
		return reading{}, fmt.Errorf("read display activity: %w", err)
	}
	activity.Evidence.AnimationPending = frames.ReadAnimationPending(ctx, dir)
	return reading{Activity: activity, Pending: activity.Evidence.AnimationPending}, nil
}

// readyClock is how the tap-ready wait maps the record's time: nil (observe the screen instead) unless the device runs at the
// host's rate. After a freeze that is the host clock less the time the device was held.
func (e *tapEvidence) readyClock() func(model.MonotonicNS) (model.MonotonicNS, bool) {
	clock := hostfacts.ReadDeviceClock(&e.session, e.native.uid)
	if e.session.TimeScale != 1 || clock.Rate() != 1 {
		return nil
	}
	return clock.HostTime
}

// pixelWatchAge is how old the device's last input must be for the wait to watch pixels. Right after an input a push may
// not have started drawing for about 290 ms, so a screen that is still proves nothing (taplat r1: INFERRED, a tap could land on
// the old screen); 700 ms is past that.
const pixelWatchAge = 700 * time.Millisecond

// waitForQuietScreen applies quietWatch to this device's display record.
func (e *tapEvidence) waitForQuietScreen(ctx context.Context) (quietResult, error) {
	onHost := e.readyClock()
	dir, err := e.open(ctx)
	if err != nil {
		// no display directory is a missing record: the wait runs on gaps and ends at its limit, as Python's does
		return quietWait(ctx, e.native.clock, onHost, func() (reading, error) { return reading{}, err })
	}
	defer func() { _ = dir.Close() }()
	read := func() (reading, error) {
		return readDisplay(ctx, dir, e.session.Geometry.Width, e.session.Geometry.Height)
	}
	var pixels func() (reading, error)
	if last, known := e.native.lastInput(e.device); known && time.Duration(e.native.clock.Now()-last) >= pixelWatchAge {
		pixels = e.pixelReader(ctx)
	}
	return quietWatch(ctx, e.native.clock, onHost, read, pixels)
}

// pixelReader reads the screen as the wait's "activity": Count is how many captures differed from the one before, Damage the exact
// box of the pixels that differed in the last one (Python's _flow_change_bounds: a text caret is a box a few pixels across, which a
// grid of tiles cannot tell from a screen that moves). A capture that fails is a gap, as an unreadable record is. The wait over
// pixels does not ask whether QuartzCore reports an animation: the pixels say what moves (Python's pixel wait does not either).
func (e *tapEvidence) pixelReader(ctx context.Context) func() (reading, error) {
	return contentReader(ctx, e.captureContent)
}

func contentReader(ctx context.Context, capture func(context.Context) (frames.Content, error)) func() (reading, error) {
	var previous *frames.Content
	var count int64
	var damage *model.Rect
	return func() (reading, error) {
		content, err := capture(ctx)
		if err != nil {
			previous = nil
			return reading{}, err
		}
		if previous != nil {
			if box, changed := content.ChangeBox(previous); changed {
				count++
				damage = &box
			}
		}
		previous = &content
		return reading{Activity: frames.Activity{Evidence: model.Activity{Count: count, Damage: damage}}}, nil
	}
}
