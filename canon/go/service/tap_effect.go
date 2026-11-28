package service

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"

	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/settle"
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
	ScreenMayBeStale     bool            `json:"screen_may_be_stale,omitempty"`
	Note                 string          `json:"note,omitempty"`
	Check                string          `json:"check,omitempty"`
	Unjudged             string          `json:"unjudged,omitempty"`
	JudgedAfterAnimation bool            `json:"judged_after_animation,omitempty"`
}

// tapWatched is the part of a reply that a tap which waited for the screen adds.
type tapWatched struct { //nolint:govet // wire key order
	Effect       *tapEffect `json:"effect,omitempty"`
	Settled      *bool      `json:"settled,omitempty"`
	SettleMS     *int64     `json:"settle_ms,omitempty"`
	SettleWallMS *int64     `json:"settle_wall_ms,omitempty"`
	// Animating is the looping region, x, y, width and height in display points.
	Animating  []int64 `json:"animating,omitempty"`
	SettleNote string  `json:"settle_note,omitempty"`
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
	screen, err := device.Screen(ctx)
	if err != nil {
		return nil
	}
	return &screen
}

// watchedEffect builds what the reply says after the settle ended. It never fails the call: the input is already delivered.
func watchedEffect(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, input *model.TapArgs,
	result *tapservice.Result, before *tapservice.Screen, explain bool) *tapWatched {
	scale := float64(max(1, device.Snapshot.TimeScale))
	settled := result.Settlement == settle.Settled
	wall := float64(result.Stages.Settle) / 1e6
	appMS := int64(math.RoundToEven(wall / scale))
	out := &tapWatched{Settled: &settled, SettleMS: &appMS}
	if device.Snapshot.TimeScale > 1 {
		wallMS := int64(math.RoundToEven(wall))
		out.SettleWallMS = &wallMS
	}
	if m := result.Moving; m != nil {
		out.Animating = []int64{m.X, m.Y, m.Width, m.Height}
	}
	if !settled {
		limit := float64(device.SettleLimit) / 1e9 / scale
		out.SettleNote = "still changing after " + strconv.FormatFloat(limit, 'g', 6, 64) +
			" app s (an animation or a load): wait-for LABEL, or --settle-timeout"
	}

	effect := &tapEffect{ScreenChanged: screenChanged(device, result)}
	out.Effect = effect
	after := readScreen(ctx, device)
	motion := interfaceMotion(device.Geometry, before, result.Moving)
	if before != nil && after != nil {
		compareScreens(effect, before, after, motion, explain)
	}
	aimedAt(effect, before, input.Point, motion)
	if !effect.ScreenChanged && before != nil && settled && is(effect.TreeChanged) {
		effect.ScreenMayBeStale = true
		effect.Note = "Screen may be stale. The tree changed while the screen showed no change."
		effect.Check = "frostline logs --run " + shellWord(device.Run) + " --native --grep 'frostline-host-request throttled'"
	}
	unchanged := !effect.ScreenChanged && !is(effect.TreeChanged)
	if unchanged && effect.TargetAnimating {
		unchanged = judgeAfterAnimation(ctx, runner, device, result, effect, before)
	}
	if unchanged {
		switch {
		case is(effect.Covered):
			effect.Note = "no effect: another view covers the target"
		case effect.TargetHittable != nil && !*effect.TargetHittable:
			effect.Note = "no effect: nothing tappable is at that point"
		default:
			effect.Note = "no effect: neither the screen nor the tree changed"
		}
	}
	return out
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
// about navigation. explain adds navigated_by, Python's FROSTLINE_STAGES diagnostic.
func compareScreens(effect *tapEffect, before, after *tapservice.Screen, moving *model.Rect, explain bool) {
	changed := before.Signature != after.Signature
	was, now := locator.NavOf(locator.Outside(before.Nodes, moving)), locator.NavOf(locator.Outside(after.Nodes, moving))
	reason := locator.NavChanged(&was, &now, navLabelChanges)
	navigated := reason != ""
	effect.TreeChanged, effect.Navigated = &changed, &navigated
	if explain {
		effect.NavigatedBy = json.RawMessage("null")
		if navigated {
			effect.NavigatedBy = json.RawMessage(strconv.Quote(reason))
		}
	}
}

// aimedAt says what was under the tapped point before the input.
func aimedAt(effect *tapEffect, before *tapservice.Screen, point model.Point, moving *model.Rect) {
	if m := moving; m != nil && point.X >= float64(m.X) && point.X < float64(m.X+m.Width) &&
		point.Y >= float64(m.Y) && point.Y < float64(m.Y+m.Height) {
		effect.TargetAnimating = true
	}
	if before == nil || len(before.Elements) == 0 {
		return
	}
	element, found := locator.At(before.Elements, point.X, point.Y)
	hittable := found && !element.Covered
	effect.TargetHittable = &hittable
	if found {
		covered := element.Covered
		effect.Covered, effect.Target = &covered, element.Name
	}
}

// judgeAfterAnimation watches again until the animation under the target is over, then judges the screen outside what had
// been looping, and a fresh tree. It returns whether the tap still shows no effect.
func judgeAfterAnimation(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, result *tapservice.Result,
	effect *tapEffect, before *tapservice.Screen) bool {
	limit, err := budget.WallDuration(afterAnimation, device.Snapshot.TimeScale)
	if err != nil {
		return true
	}
	still, err := runner.Rewatch(ctx, device, result.Receipt, limit)
	if err != nil || !still {
		effect.Unjudged = "the target kept animating; the effect could not be judged from the screen"
		return false
	}
	if device.PixelsChanged != nil {
		if changed, known := device.PixelsChanged(result.Moving); known {
			effect.ScreenChanged = effect.ScreenChanged || changed
		}
	}
	effect.JudgedAfterAnimation = true
	if after := readScreen(ctx, device); before != nil && after != nil {
		changed := is(effect.TreeChanged) || before.Signature != after.Signature
		effect.TreeChanged = &changed
	}
	return !effect.ScreenChanged && !is(effect.TreeChanged)
}

var plainShellWord = regexp.MustCompile(`^[A-Za-z0-9_@%+=:,./-]+$`)

// shellWord quotes a word for a shell as Python's shlex.quote does.
func shellWord(word string) string {
	if word != "" && plainShellWord.MatchString(word) {
		return word
	}
	return fmt.Sprintf("'%s'", strings.ReplaceAll(word, "'", `'"'"'`))
}
