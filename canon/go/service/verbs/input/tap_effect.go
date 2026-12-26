package inputverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"math"
	"strconv"
	"time"

	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// What a waiting tap's reply says the input did. The rules and the keys are the Python verb's (Settle._finish).

//nolint:govet // field order is part of the recorded CLI JSON stream.
type tapEffect struct {
	ScreenChanged bool `json:"screen_changed"`
	// A nil value is Python's null: the tree could not be read, or no element was looked up.
	TreeChanged    *bool `json:"tree_changed"`
	Navigated      *bool `json:"navigated"`
	TargetHittable *bool `json:"target_hittable"`
	Covered        *bool `json:"covered"`
	// NavigatedBy is "navigation", "labels" or null (what decided navigated), and absent unless asked for.
	NavigatedBy          json.RawMessage `json:"navigated_by,omitempty"`
	TargetAnimating      bool            `json:"target_animating,omitempty"`
	Target               string          `json:"target,omitempty"`
	CoveredBy            string          `json:"covered_by,omitempty"`
	ScreenMayBeStale     bool            `json:"screen_may_be_stale,omitempty"`
	Note                 string          `json:"note,omitempty"`
	Check                string          `json:"check,omitempty"`
	Unjudged             string          `json:"unjudged,omitempty"`
	JudgedAfterAnimation bool            `json:"judged_after_animation,omitempty"`
}

// Watched is the part of a reply that a tap which waited for the screen adds.
type Watched struct { //nolint:govet // wire key order
	Effect  *tapEffect `json:"effect,omitempty"`
	Settled *bool      `json:"settled,omitempty"`
	// FirstEffectMS is how long after delivery the input's first effect showed, in app ms, for a call that answered then and
	// left the rest of the settle to the next call on the device.
	FirstEffectMS *int64 `json:"first_effect_ms,omitempty"`
	SettleMS      *int64 `json:"settle_ms,omitempty"`
	SettleWallMS  *int64 `json:"settle_wall_ms,omitempty"`
	// Animating is the looping region, x, y, width and height in display points.
	Animating  []int64 `json:"animating,omitempty"`
	SettleNote string  `json:"settle_note,omitempty"`
	// AppExit is the supervisor's account of the app's exit, for an input after which the app ended, and Said the way on after that.
	AppExit json.RawMessage `json:"app_exit,omitempty"`
	nextstep.Said
	// lateDraw is how long the settle watched a screen that had not drawn after its tree changed: part of settle_ms, and a stage
	// of its own.
	lateDraw time.Duration
	// activity is the display's activity record as the settle and its watches read it, oldest first, each with how long before
	// the effect was built it was read: --expect-change judges these as well as its own later reads.
	activity []service.ActivitySample
}

// navLabelChanges is how many labels must come and go for a changed label set to count as another screen (Python's
// min_label_changes for a tap).
const navLabelChanges = 2

// afterAnimation is how long a tap on an animating target that seemed to do nothing is watched again (Python's
// AFTER_ANIMATION_S).
const afterAnimation model.AppMilliseconds = 3000

// readScreen is nil when the tree cannot be read: the action has happened or will, so the effect says "unknown" and the tap
// does not fail.
func readScreen(ctx context.Context, device *tapservice.Call) *tapservice.Screen {
	if device.Screen == nil {
		return nil
	}
	watched, stop := device.WhileAppRuns(ctx)
	defer stop()
	screen, err := device.Screen(watched, device.Args.Point)
	if err != nil {
		return nil
	}
	return &screen
}

// watchedEffect builds what the reply says after the settle ended. It never fails the call: the input is already delivered.
func watchedEffect(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, input *model.TapArgs,
	result *tapservice.Result, before *tapservice.Screen, explain bool) *Watched {
	scale := float64(max(1, device.Snapshot.TimeScale))
	settled := result.Settlement == settle.Settled
	wall := float64(result.Stages.Settle) / 1e6
	appMS := int64(math.RoundToEven(wall / scale))
	wallMS := int64(math.RoundToEven(wall))
	out := &Watched{Settled: &settled, SettleMS: &appMS}
	if device.Snapshot.TimeScale > 1 {
		out.SettleWallMS = &wallMS
	}
	// counted adds a watch that followed the settle to the time the reply says the settle took (app ms; a scaled device's wall
	// ms too), as the settle's own time is.
	counted := func(took model.HostDurationNS) {
		wall += float64(took) / 1e6
		appMS, wallMS = int64(math.RoundToEven(wall/scale)), int64(math.RoundToEven(wall))
		out.lateDraw += time.Duration(took)
	}
	if m := result.Moving; m != nil {
		out.Animating = []int64{m.X, m.Y, m.Width, m.Height}
	}
	if !settled {
		out.SettleNote = unsettledNote(float64(device.SettleLimit) / 1e9 / scale)
	}

	seen := result.Seen
	defer func() { out.activity = activitySamples(seen, runner.Now()) }()
	effect := &tapEffect{ScreenChanged: screenChanged(device, result)}
	out.Effect = effect
	defer func() { // whatever was read of it: the app may have ended before that, or while it was read
		if end := endOf(ctx, device, ports.EndAccountWait); end != nil {
			out.appEnded(end, device.Name)
		}
	}()
	after := readScreen(ctx, device)
	motion := interfaceMotion(device.Geometry, before, result.Moving)
	if before != nil && after != nil {
		compareScreens(effect, before, after, motion, explain)
	}
	if !effect.ScreenChanged && before != nil && settled && result.Moving == nil && is(effect.TreeChanged) {
		// The tree moved and the screen has not drawn yet: the app answered late (the first tap after a launch). Watch the
		// screen for what it still owes, so the reply is not given on a screen that is about to change.
		watch := waitForLateDraw(ctx, runner, device, result)
		seen = append(seen, watch.Seen...)
		counted(watch.Took) // the wait is part of the settle whether or not the screen drew
		if watch.Changed {
			effect.ScreenChanged, settled = true, watch.Settled
			if !settled { // it drew and kept moving: the reply says so, as for a settle that ran out
				out.SettleNote = unsettledNote(float64(appMS) / 1000)
			}
			if after = readScreen(ctx, device); after != nil {
				compareScreens(effect, before, after, motion, explain)
			}
		}
	}
	aimedAt(effect, before, input.Point, motion)
	if !effect.ScreenChanged && before != nil && settled && is(effect.TreeChanged) {
		effect.ScreenMayBeStale = true
		effect.Note = "Screen may be stale. The tree changed while the screen showed no change."
		effect.Check = "frostline logs --run " + observe.ShellQuote(device.Run) + " --native --grep 'frostline-host-request throttled'"
	}
	unchanged := !effect.ScreenChanged && !is(effect.TreeChanged)
	if unchanged && effect.TargetAnimating {
		var watched []tapservice.Seen
		unchanged, watched = judgeAfterAnimation(ctx, runner, device, result, effect, before)
		seen = append(seen, watched...)
	}
	if is(effect.Covered) {
		// The point was under another view or window: whatever changed, the touch went to that, not to the target.
		effect.Note = coveredNote(effect, unchanged)
	} else if unchanged {
		switch {
		case effect.TargetHittable != nil && !*effect.TargetHittable:
			effect.Note = "no effect: nothing tappable is at that point"
		case effect.TreeChanged == nil && effect.Unjudged != "":
			effect.Note = "no effect seen: the screen did not change, but " + effect.Unjudged
		default:
			effect.Note = "no effect: neither the screen nor the tree changed"
		}
	}
	return out
}

// coveredNote says the tap went to what covers its target: a sheet, a floating window (a dev overlay, a chat bubble).
func coveredNote(effect *tapEffect, unchanged bool) string {
	by := ""
	if effect.CoveredBy != "" {
		by = " " + strconv.Quote(effect.CoveredBy)
	}
	if unchanged {
		return "no effect: another view" + by + " covers the target"
	}
	return "the target is covered by another view" + by + ": the tap went to it, not to the target"
}

// unsettledNote is what a reply says when the screen was still changing after app seconds (Python's settle note).
func unsettledNote(appSeconds float64) string {
	return "still changing after " + strconv.FormatFloat(appSeconds, 'g', 6, 64) +
		" app s (an animation or a load): wait LABEL"
}

func is(value *bool) bool { return value != nil && *value }

// screenChanged is whether the pixels moved after the input. With an accepted loop, only what differs from the screen before
// the input outside the looping region counts.
func screenChanged(device *tapservice.Call, result *tapservice.Result) bool {
	if result.Moving != nil && device.PixelsChanged != nil {
		if changed, known := device.PixelsChanged(result.Moving); known {
			return changed
		}
	}
	return result.Changed
}

// interfaceMotion is the looping display region in the interface points the screens and the tapped point are in, as the
// screen before the input was oriented (Python's motion).
func interfaceMotion(display model.Geometry, before *tapservice.Screen, moving *model.Rect) *model.Rect {
	if moving == nil || before == nil || before.Orientation == 0 {
		return moving
	}
	turned := display.InterfaceRect(before.Orientation, *moving)
	return &turned
}

// compareScreens fills tree_changed and navigated. Labels inside the looping region are an animation's, so they say nothing
// about navigation. When a part of either screen was not read, both stay unknown, unless what was read proves another screen. explain
// adds navigated_by, Python's FROSTLINE_STAGES diagnostic.
func compareScreens(effect *tapEffect, before, after *tapservice.Screen, moving *model.Rect, explain bool) {
	was, now := locator.NavOf(locator.Outside(before.Nodes, moving)), locator.NavOf(locator.Outside(after.Nodes, moving))
	reason := locator.NavProven(&was, &now, navLabelChanges, service.NavEvidence(before.Cut, after.Cut))
	navigated := reason != ""
	effect.TreeChanged, effect.Navigated = treeChanged(before, after), &navigated
	if cut := cmp.Or(after.Cut, before.Cut); cut != nil && !navigated {
		effect.Navigated, effect.Unjudged = nil, cut.Unread()
	} else if cut != nil {
		effect.TreeChanged = &navigated
	}
	if explain {
		effect.NavigatedBy = json.RawMessage("null")
		if navigated {
			effect.NavigatedBy = json.RawMessage(strconv.Quote(reason))
		}
	}
}

// treeChanged says whether the app's elements differ, nil when a part of either screen was not read: two reads of one screen can end
// at different places.
func treeChanged(before, after *tapservice.Screen) *bool {
	if before.Cut != nil || after.Cut != nil {
		return nil
	}
	changed := before.Signature != after.Signature
	return &changed
}

// aimedAt says what was under the tapped point before the input.
func aimedAt(effect *tapEffect, before *tapservice.Screen, point model.Point, moving *model.Rect) {
	if point.Space == 0 {
		return // a swipe or a key aims at no element (Python looks one up only for a tap)
	}
	if m := moving; m != nil && point.X >= float64(m.X) && point.X < float64(m.X+m.Width) &&
		point.Y >= float64(m.Y) && point.Y < float64(m.Y+m.Height) {
		effect.TargetAnimating = true
	}
	if before == nil || len(before.Elements) == 0 {
		return
	}
	element, found := locator.At(before.Elements, point.X, point.Y)
	if !found && before.Cut != nil {
		return // what is there may not have been read
	}
	covered := found && element.CoveredAtPoint(point.X, point.Y)
	hittable := found && !covered
	effect.TargetHittable = &hittable
	if found {
		effect.Covered, effect.Target = &covered, element.Name
		if covered {
			effect.CoveredBy = element.CoveredBy
		}
	}
}

// lateDraw is how long a screen whose tree has already changed is watched for the first pixel change after the settle ended
// (app time).
const lateDraw model.AppMilliseconds = 1500

// waitForLateDraw watches the screen again until it draws and goes still, or lateDraw has passed: an unchanged screen may not
// settle sooner than that.
func waitForLateDraw(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call,
	result *tapservice.Result) tapservice.Rewatched {
	limit, err := budget.WallDuration(lateDraw, device.Snapshot.TimeScale)
	if err != nil {
		return tapservice.Rewatched{}
	}
	watch, err := runner.Rewatch(ctx, device, result.Receipt, limit, device.Windows.Unchanged+limit)
	if err != nil {
		return tapservice.Rewatched{}
	}
	return watch
}

// judgeAfterAnimation watches again until the animation under the target is over, then judges the screen outside what had
// been looping, and a fresh tree. It returns whether the tap still shows no effect, and the activity reads of the watch.
func judgeAfterAnimation(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, result *tapservice.Result,
	effect *tapEffect, before *tapservice.Screen) (bool, []tapservice.Seen) {
	limit, err := budget.WallDuration(afterAnimation, device.Snapshot.TimeScale)
	if err != nil {
		return true, nil
	}
	watch, err := runner.Rewatch(ctx, device, result.Receipt, limit, 0)
	if err != nil || !watch.Settled {
		effect.Unjudged = "the target kept animating; the effect could not be judged from the screen"
		return false, watch.Seen
	}
	if device.PixelsChanged != nil {
		if changed, known := device.PixelsChanged(result.Moving); known {
			effect.ScreenChanged = effect.ScreenChanged || changed
		}
	}
	effect.JudgedAfterAnimation = true
	if after := readScreen(ctx, device); before != nil && after != nil {
		if changed := treeChanged(before, after); !is(effect.TreeChanged) {
			effect.TreeChanged = changed
		}
	}
	return !effect.ScreenChanged && !is(effect.TreeChanged), watch.Seen
}

// activitySamples is what the settle read of the display's activity record, as the expectation's watch reads it: each read's
// count and damage box, and how long before now it was read.
func activitySamples(seen []tapservice.Seen, now model.MonotonicNS) []service.ActivitySample {
	out := make([]service.ActivitySample, 0, len(seen))
	for _, s := range seen {
		out = append(out, service.ActivitySample{Ago: time.Duration(max(now-s.At, 0)), Read: observe.ActivityOf(s.Activity)})
	}
	return out
}
