package inputverbs

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"maps"
	"math"
	"slices"
	"strconv"
	"time"

	"frostline/api/wire"
	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// TapLabel serves `tap LABEL`: the visible node the label names, tapped once. Of the matches it takes the ones a touch
// reaches (the app's hit test, and not under the keyboard), the exact label before a partial one, a hosted sheet or the system
// alert before the app's own screen, a control before a plain view, and of those the last (the topmost). A match under the keyboard
// is scrolled out from under it, twice at most. The tap waits for the screen under the target to stop moving and takes the node
// again from the settled screen: a sheet's tree frame is final while it still slides.
type TapLabel struct{ verbs *Verbs }

// TapLabel returns the tap-by-label handler.
func (v *Verbs) TapLabel() *TapLabel { return &TapLabel{verbs: v} }

// tapLabelOf is the label a tap names: its first positional when that is neither a number nor a ref, and with --set also --text, for a
// label that reads as a number.
func tapLabelOf(args *schema.TapArgs) (string, bool) {
	if len(args.Set) != 0 && args.X == nil && args.Text != nil {
		return *args.Text, true
	}
	if args.X == nil || args.X.Text == nil || locator.IsReference(*args.X.Text) {
		return "", false
	}
	return *args.X.Text, true
}

// LabelledTap serves a tap that names a label (`tap LABEL`) with the tap-by-label handler, and hands every other tap to next.
func (v *Verbs) LabelledTap(next service.Handler) service.Handler {
	label := v.Serve(v.TapLabel())
	return func(ctx context.Context, call *service.Request) (service.Reply, error) {
		if args, ok := typedArgs[schema.TapArgs](call.Args); ok {
			if _, named := tapLabelOf(args); named || len(args.Set) != 0 {
				return label(ctx, call)
			}
		}
		return next(ctx, call)
	}
}

// WithLabels sets what `tap LABEL` needs: find's search for its label, and the height of the status bar of a device.
func (v *Verbs) WithLabels(finder service.Finder, bar StatusBar) *Verbs {
	v.finder, v.statusBar = finder, bar
	return v
}

// TapNative is the tap, ready to register: the Go tap, and a hold the control socket cannot press as a plan of one finger.
func (v *Verbs) TapNative(runner *tapservice.Runner, target TapTarget, options ...TapOption) service.Native {
	native := TapNative(runner, v.foregroundOnly(target), options...)
	native.Handle = v.LabelledTap(v.LongPress(native.Handle))
	return native
}

const (
	// labelSettle is the longest a tap by label waits for the screen under its target to stop moving, and labelQuiet how long that
	// screen must be still, both in app time. Still is what a settle calls still (settleQuiet): an input's settle that just ended
	// on a quiet screen leaves it still for the next tap, which then holds no second, longer window (h2h 12-15: 250 ms, about
	// 360 ms a verified tap in a loop).
	labelSettle = 1.5
	labelQuiet  = float64(settleQuiet) / 1000
	// labelFresh is the least a tap by label watches the screen under its target, in app seconds, however long the display had been
	// still before: three frames, so an animation committed just before the tap shows its first frames.
	labelFresh = 0.05
	// labelFrames is how many presented frames in a row must show the target's own cells unchanged for it to count as still while
	// another part of the screen keeps drawing (the last tap's button fading, a spinner): an animation that moves the target
	// changes its pixels in every frame, and the rest of the screen says nothing about it.
	labelFrames = 2
	// labelTransition is the share of the screen's cells that, changed between two reads, make the screen a transition (a push,
	// a pop, a sheet): the target's own cells then may hold by chance, a blank part of the screen that slides in where the tree
	// already puts the target (FlowProbe's reset after confirm, 12-16), so only the quiet of the target's tiles says it is still.
	labelTransition = 1.0 / 3
	// restPoll is the longest wait for a next frame between two looks at a target the app says is moving.
	restPoll = 50 * time.Millisecond
	// labelComing is the longest a tap looks on for a name that is not there while the screen still moves, in app seconds.
	labelComing = 1.0
	// A match no touch reaches is looked at again for this long, at least, in app seconds.
	coveredWait = 2.0
	coveredPoll = 500 * time.Millisecond
	// The scroll that takes a match out from under the keyboard: attempts, its length in app time, and the pause after it.
	labelScrolls   = 2
	labelScrollMS  = 350
	labelScrollGap = 800 * time.Millisecond
	// pointsBelow is the margin below the status bar's band within which a node is only reachable through the band.
	pointsBelow = 4.0
	// controlHoldMS is the longest hold a tap presses for as down, wait, up; a longer one is a plan of keep-alive frames.
	controlHoldMS = 10_000
)

type labelCall struct { //nolint:govet // read order
	wait     *schema.NumberOrText
	index    *int64
	label    string
	options  common
	set      []string // the value of --set, one for each wheel of a picker
	scroll   int64
	hold     int64
	contains bool
}

func parseTapLabel(call *service.Request) (labelCall, error) {
	args, ok := typedArgs[schema.TapArgs](call.Args)
	if !ok {
		return labelCall{}, &model.InvalidValue{Field: "tap arguments"}
	}
	label, named := tapLabelOf(args)
	if !named {
		if len(args.Set) != 0 {
			return labelCall{}, refusal(nextstep.Help("tap"), "tap --set takes the LABEL of a control (--text LABEL when that is a number), not a point or a ref")
		}
		return labelCall{}, refusal(nextstep.Help("tap"), "tap takes a LABEL")
	}
	if err := supported("tap", call.Args.Flags(), "--contains", "--index", "--wait", "--hold-ms", "--settle", "--scroll", "--set", "--step", "--text", "--frames", "--out"); err != nil {
		return labelCall{}, err
	}
	out := labelCall{label: label, wait: args.Wait, index: args.Index, contains: set(args.Contains), hold: defaultTapHoldMS,
		options: common{hard: args.Deadline, settle: set(args.Settle), strict: set(args.Strict),
			expect: conditionsOf(args.ExpectVisible, args.ExpectGone, args.ExpectChange, args.ExpectContains, args.ExpectTimeout, args.Step)}}
	if args.Y != nil || args.Text != nil && args.X != nil || args.Count != nil && *args.Count != 1 {
		return out, refusal(nextstep.Help("tap"), "tap takes a LABEL, --text TEXT, X Y or REF: one of them")
	}
	if args.HoldMs != nil {
		out.hold = *args.HoldMs
	}
	if err := out.options.filmed(call, args.Frames, args.Out, out.hold); err != nil {
		return out, err
	}
	out.set = args.Set
	if len(out.set) != 0 && (args.HoldMs != nil || args.Frames != nil || out.options.strict) {
		return out, refusal(nextstep.Help("tap"), "tap --set makes its own touches and reads the value back: it takes no --hold-ms, --frames or --strict")
	}
	if args.Scroll != nil {
		out.scroll = min(max(*args.Scroll, 0), observe.ScrollMaxPages)
	}
	return out, nil
}

// seekFailure is a search that did not find, as a refusal of this verb in a call about device.
func seekFailure(f *service.Failure, device wire.DeviceID) *typeFailure {
	out := &typeFailure{kind: f.Public(), class: f.Class, message: f.Message, said: f.For(device).Said()}
	for _, key := range slices.Sorted(maps.Keys(f.Fields)) {
		if key != "next" && key != "hint" && key != "or" {
			out.extra = append(out.extra, member{key, f.Fields[key]})
		}
	}
	return out
}

// Handle finds the label, picks the node and taps it once.
func (h *TapLabel) Handle(ctx context.Context, request Request) (Reply, error) {
	parsed, err := parseTapLabel(request.Call)
	if err != nil {
		return Reply{}, err
	}
	if h.verbs.finder == nil {
		return Reply{}, refusal(nextstep.Frostline("look").Hint("tap X Y takes the middle of a frame"), "this core cannot look for a label")
	}
	ctx, cancel := deadline(ctx, parsed.options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, parsed.options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	if device.device.Held != nil {
		// the tree cannot answer while frame step holds the clock
		return Reply{}, notTyped("usage", service.ClassUsage, nextstep.Frostline("frame", "resume").Hint("or tap X Y, which reads no screen"),
			"tap LABEL reads the screen, and a frame-step take holds the device clock")
	}
	run := &labelRun{TapLabel: h, labelCall: parsed, o: &device, keep: &choice{skipped: map[string]bool{}}}
	return run.tap(ctx)
}

// labelRun is one tap-by-label call in flight.
type labelRun struct { //nolint:govet // read order
	*TapLabel
	labelCall
	o      *opened
	obs    ports.Observer
	keep   *choice
	found  service.Found
	report *observe.ScrollReport
	// skippedCovered and scrolledOut say what the keyboard cost: the matches left out, and the scrolls it took.
	skippedCovered, scrolledOut int
	// shown is the display's presentation count read before the first look of the screen, when it could be read: while the
	// count stays the same, no frame was presented since that look, so its view is the screen's.
	shown      uint64
	shownKnown bool
	// early is the screen's tiles read before the first look when the display was drawing then: a target whose cells hold from
	// it through the frames after the look stood still while the look read the tree, so that tree's view of it stands. They cost
	// a drawn frame, so they are read only on a device whose last tap by label needed pixels (Verbs.byPixels).
	early earlyTiles
	// off says that the target stands still and the app takes no touches there, as the app last said it (ports.Hit.Off).
	off bool
	// again says the device's last tap went to this target, too, and pending is what the app last said is still coming of what that
	// tap started.
	again   bool
	pending string
}

// earlyTiles is one tiles read and the display's presentation count and the time it was taken at.
type earlyTiles struct {
	at     time.Time
	hashes observe.Hashes
	grid   observe.Grid
	count  uint64
	ok     bool
}

// look finds the label on the screen now: waiting wait app seconds, scrolling pages when it is not there.
func (r *labelRun) look(ctx context.Context, wait float64, pages int64) (service.Found, *labelView, error) {
	q := service.SeekQuery{Label: r.label, Contains: r.contains, Wait: wait, Scroll: pages, ScrollDir: "down", Indexed: r.index != nil}
	began := r.verbs.now()
	found, failed := r.verbs.finder.Seek(ctx, r.o.request.Call, r.obs, q)
	if failed != nil {
		return found, nil, seekFailure(failed, r.o.request.Call.Device)
	}
	view := viewOf(&found.Screen)
	view.at = began
	if r.index != nil && *r.index < 0 && len(found.Hits) != 0 && found.Screen.Cut != nil {
		return found, nil, r.notLast(found.Screen.Cut)
	}
	return found, view, nil
}

// notLast refuses an index that counts from the end on a screen that was not read whole: the last match may be in the part that is
// missing, and another one would get the tap.
func (r *labelRun) notLast(cut *observe.TreeCut) error {
	return notTyped("not-found", service.ClassNotFound, nextstep.Frostline("look").Hint("then tap the reference of the one you mean, or count from the start: --index 0 is the first"),
		"cannot say which %s is number %d from the end: %s; nothing was tapped", observe.PyRepr(r.label), -*r.index, cut.Unread())
}

// waitFor is --wait, in app seconds, spelled as Python echoes it: the default "0", a number as a float.
func (r *labelRun) waitFor() (float64, error) {
	given := "0"
	switch w := r.wait; {
	case w == nil:
	case w.Text != nil:
		given = *w.Text
	case w.Number != nil && *w.Number != 0:
		given = number(*w.Number).String()
	}
	parsed, err := gesture.ParseTime(given, "--wait", "s", r.o.scale())
	if err != nil {
		return 0, asRefusal(err)
	}
	r.o.times["wait"] = service.Duration{Given: parsed.Given, AppMS: parsed.AppMS, WallMS: parsed.WallMS}
	return parsed.AppMS / 1000, nil
}

func (r *labelRun) tap(ctx context.Context) (Reply, error) {
	wait, err := r.waitFor()
	if err != nil {
		return Reply{}, err
	}
	obs, err := r.verbs.screens(ctx, model.DeviceID(r.o.request.Call.Device))
	if err != nil {
		return Reply{}, unreadType(err)
	}
	r.obs = obs
	r.o.request.Call.Stages.Mark()
	r.shown, r.shownKnown = obs.Activity(ctx)
	_, byPixels := r.verbs.byPixels.Load(r.o.request.Call.Device)
	if age, told := obs.LastChangeAge(ctx); byPixels && r.shownKnown && told && age.Seconds() < labelQuiet {
		if hashes, grid, tilesErr := obs.Tiles(ctx, false); tilesErr == nil {
			r.early = earlyTiles{at: r.verbs.now(), hashes: hashes, grid: grid, count: r.shown, ok: true}
		}
	}
	found, view, err := r.look(ctx, wait, 0)
	if err != nil {
		return Reply{}, err
	}
	moving := false
	if len(found.Hits) == 0 && wait == 0 || r.mayBeComing(&found) {
		if view, moving, err = r.stillComing(ctx, &found, view); err != nil {
			return Reply{}, err
		}
	}
	if len(found.Hits) == 0 && r.scroll > 0 {
		if found, view, err = r.look(ctx, 0, r.scroll); err != nil {
			return Reply{}, err
		}
	}
	if found.Report != nil && found.Report.Pages > 0 {
		r.report = found.Report
	}
	if len(found.Hits) == 0 {
		failed := seekFailure(r.verbs.finder.NoMatch(r.label, &found), r.o.request.Call.Device)
		if moving {
			failed.message += " (the screen was still moving)"
		}
		return Reply{}, failed
	}
	r.found = found
	pool := r.candidates(ctx, obs, view, found.Hits, r.keep)
	if view.unreached(pool) {
		// every match is covered by another view: the screen may be about to change
		end := r.verbs.now().Add(time.Duration(max(wait, coveredWait) * float64(r.o.scale()) * float64(time.Second)))
		for r.verbs.now().Before(end) && (len(found.Hits) == 0 || view.unreached(pool)) && ctx.Err() == nil {
			r.verbs.poll(ctx, r.obs, coveredPoll)
			if found, view, err = r.look(ctx, 0, 0); err != nil {
				return Reply{}, err
			}
			pool = r.candidates(ctx, obs, view, found.Hits, r.keep)
		}
		if len(found.Hits) == 0 {
			return Reply{}, r.lost(&found)
		}
	}
	if pool, view, err = r.clearOfKeyboard(ctx, view, pool); err != nil {
		return Reply{}, err
	}
	r.o.request.Call.Stages.Lap("seek")
	if len(r.set) != 0 {
		return r.bring(ctx, view, r.pick(view, pool))
	}
	return r.settleAndTap(ctx, view, r.pick(view, pool))
}

// mayBeComing says that nothing on the screen shows the name and only identifiers have it in them. While the screen moves, what has the
// name may still come. MEASURED on iOS 27.2: Settings names its rows com.apple.settings.general.keyboard and so on, so a `tap Settings` in
// the middle of the push, before the back button was there, opened Keyboard.
func (r *labelRun) mayBeComing(found *service.Found) bool {
	return !r.contains && observe.OnlyInIdentifiers(found.Screen.Nodes, r.label, found.Hits)
}

// stillComing looks again for a name that is not on a screen that still moves, or that only identifiers there have in them. A page that slides in comes after the page before it, and a
// tap with an expected text does not wait for the last input to settle (service/tails.go, overtakes), so its look can come in the middle
// of the slide (MEASURED 2026-12-23: 20 of 60 such taps ended with not-found). It ends with the name, with a look that began after the
// screen's last change, or after labelComing. A name the page that leaves has is mostly there at the first look, so one that comes is
// mostly on the page that comes. What makes it safe is settleAndTap: it taps only where the button stands still and the app takes touches
// (during a push UIKit takes none), and takes it from a new look until then. A screen at rest is not looked at again. found is the last
// look's, and moving says that the name is not there and the screen still moved.
func (r *labelRun) stillComing(ctx context.Context, found *service.Found, view *labelView) (_ *labelView, moving bool, err error) {
	end := r.verbs.now().Add(time.Duration(labelComing * float64(r.o.scale()) * float64(time.Second)))
	for (len(found.Hits) == 0 || r.mayBeComing(found)) && ctx.Err() == nil {
		age, told := r.obs.LastChangeAge(ctx)
		moving = told && age.Seconds() < labelQuiet || r.animationPending(ctx)
		if !moving && (!told || age >= r.verbs.now().Sub(view.at)) || !r.verbs.now().Before(end) {
			break
		}
		if moving {
			r.verbs.poll(ctx, r.obs, restPoll)
		}
		if *found, view, err = r.look(ctx, 0, 0); err != nil {
			return view, false, err
		}
	}
	return view, moving && len(found.Hits) == 0, nil
}

// clearOfKeyboard keeps the matches the keyboard does not cover. When it covers them all, the content above it is scrolled up (twice
// at most) and the screen read again; still covered is a refusal, never a tap on the keyboard.
func (r *labelRun) clearOfKeyboard(ctx context.Context, view *labelView, pool []int) ([]int, *labelView, error) {
	for attempt := 0; ; attempt++ {
		keyboards := view.keyboardViews()
		free := slices.DeleteFunc(slices.Clone(pool), func(i int) bool { return view.covering(i, keyboards) })
		if len(free) != 0 || len(keyboards) == 0 {
			if len(free) < len(pool) {
				r.skippedCovered, r.scrolledOut = len(pool)-len(free), attempt
			}
			if len(free) != 0 {
				pool = free
			}
			return pool, view, nil
		}
		if attempt == labelScrolls {
			frames := [][]float64{}
			for _, i := range pool[:min(len(pool), labelReceivers)] {
				frames = append(frames, view.raw[i].Frame)
			}
			failed := notTyped("occluded", service.ClassFailed, nextstep.OfKind("occluded", ""),
				"%s is only under the keyboard; scrolled twice and it stayed covered", observe.PyRepr(r.label))
			failed.extra = []member{{"frames", frames}}
			return nil, nil, failed
		}
		if err := r.scrollOut(ctx, view, keyboards, pool[len(pool)-1], attempt+1); err != nil {
			return nil, nil, err
		}
		r.verbs.pause(ctx, labelScrollGap)
		found, next, err := r.look(ctx, 0, 0)
		if err != nil {
			return nil, nil, err
		}
		view = next
		if pool = r.candidates(ctx, r.obs, view, found.Hits, r.keep); len(pool) == 0 {
			return nil, nil, notTyped("not-found", service.ClassNotFound, notThere(r.label, r.contains),
				"no visible node labelled %s after scrolling it out from under the keyboard", observe.PyRepr(r.label)).searched(view.screen.Cut, r.label)
		}
	}
}

// scrollOut drags the content above the keyboard up, so that the match is clear of it.
func (r *labelRun) scrollOut(ctx context.Context, w *labelView, keyboards []*observe.Node, match, n int) error {
	width, _ := w.screen.Geometry.Bounds(model.SpaceInterface)
	top := w.height() * 0.6
	if len(keyboards) != 0 {
		top = keyboards[0].Frame[1]
		for _, k := range keyboards {
			top = min(top, k.Frame[1])
		}
	}
	aim := w.up[match].Center[1]
	travel := math.Min(math.Max(aim-(top-80), 120), top-140)
	x, y := float64(width)/2, math.Max(math.Min(top-40, aim), 200)
	geometry := w.screen.Geometry
	x0, y0 := geometry.DisplayPoint(w.screen.Orientation, x, y)
	x1, y1 := geometry.DisplayPoint(w.screen.Orientation, x, math.Max(y-travel, 100))
	plan := gesture.Swipe{X0: x0, Y0: y0, X1: x1, Y1: y1, MS: labelScrollMS}
	steps, err := plan.Plan()
	if err != nil {
		return asRefusal(err)
	}
	_, err = r.verbs.sendAlso(ctx, r.o, steps, "tap-label-scroll", n)
	return err
}

// sendAlso is one more input of a call that has its own: journaled once under an id of its own, without watching the screen.
func (v *Verbs) sendAlso(ctx context.Context, o *opened, steps []gesture.Step, name string, n int) (sent, error) {
	call := *o.request.Call
	sum := sha256.Sum256([]byte(name + "/" + string(o.request.Call.RequestID) + "/" + strconv.Itoa(n)))
	call.RequestID = model.RequestID(hex.EncodeToString(sum[:16]))
	second := *o
	second.request.Call, second.options.immediate, second.before = &call, true, nil
	second.device.Call.Baseline = nil
	return v.send(ctx, &second, steps)
}

// stillness is what the wait for the screen under the target saw.
type stillness struct {
	stable    *bool
	waitedMS  int64
	animating bool
	// spansLook says the target's cells held from before the first look: the look's view of it stands.
	spansLook bool
}

// holdStill waits until the screen under the node has stopped moving, at most labelSettle of app time: a tap on a sheet that still
// slides would land where the target was. The time the display had already been still when the watch began counts towards
// labelQuiet (an animation QuartzCore still runs without drawing does not restart it), but the watch lasts labelFresh at least.
// began is when the wait for the target started.
func (r *labelRun) holdStill(ctx context.Context, w *labelView, i int, began time.Time) stillness {
	scale := float64(r.o.scale())
	var watch *observe.StillWatch
	var last struct {
		hashes observe.Hashes
		grid   observe.Grid
		count  uint64
		ok     bool
	}
	// steady counts the presented frames after first that showed the target's cells as first did; from is when first was
	// read, and spans says first is the tiles read before the call's first look. prev is the last read's cells, and moved says
	// a read showed a transition: the target's cells alone then say nothing.
	var steady struct {
		from   time.Time
		cells  []int
		first  []uint32
		prev   []uint32
		frames int
		spans  bool
		moved  bool
	}
	if e := r.early; e.ok && r.report == nil && r.scrolledOut == 0 {
		last.hashes, last.grid, last.count, last.ok = e.hashes, e.grid, e.count, true
		steady.first, steady.prev, steady.from, steady.spans = e.hashes.Cells, e.hashes.Cells, e.at, true
	}
	for ctx.Err() == nil {
		count, known := r.obs.Activity(ctx)
		hashes, grid, err := last.hashes, last.grid, error(nil)
		read := !known || !last.ok || count != last.count
		if read { // a frame presented since the last tiles: read them again
			hashes, grid, err = r.obs.Tiles(ctx, false)
			last.hashes, last.grid, last.count, last.ok = hashes, grid, count, err == nil && known
		}
		t := r.verbs.now().Sub(began).Seconds() / scale
		if err == nil {
			if watch == nil {
				var target map[int]bool
				if f := w.raw[i].Frame; len(f) == 4 {
					target = grid.TilesIn([4]float64{f[0], f[1], f[2], f[3]})
					steady.cells = grid.CellsIn([4]float64{f[0], f[1], f[2], f[3]})
				}
				if len(target) == 0 {
					target = nil
				}
				watch = observe.NewStillWatch(grid, labelQuiet, false, target, 0, false)
				// The display's own record says how long nothing on it has changed (read after these tiles, so no older than they
				// are): the first sample stands for that whole time. A device whose clock is not the host's cannot tell it.
				if age, told := r.obs.LastChangeAge(ctx); told && age > 0 {
					watch.Feed(t-min(age.Seconds(), labelQuiet), hashes.Tiles)
				}
			}
			if read && known {
				if steady.prev != nil && observe.ChangedShare(steady.prev, hashes.Cells) > labelTransition {
					steady.moved = true
				}
				steady.prev = hashes.Cells
				switch {
				case steady.first == nil:
					steady.first, steady.from = hashes.Cells, r.verbs.now()
				case observe.SameCells(steady.first, hashes.Cells, steady.cells):
					steady.frames++
				default:
					steady.first, steady.from, steady.frames, steady.spans = hashes.Cells, r.verbs.now(), 0, false
				}
			}
			if !steady.moved && steady.frames >= labelFrames && r.verbs.now().Sub(steady.from).Seconds()/scale >= labelFresh {
				yes := true
				return stillness{waitedMS: r.wallMS(began), stable: &yes, spansLook: steady.spans}
			}
			if verdict := watch.Feed(t, hashes.Tiles); verdict != nil && (t >= labelFresh || !verdict.Still) {
				yes := verdict.Still
				return stillness{waitedMS: r.wallMS(began), stable: &yes}
			}
		}
		if t >= labelSettle {
			break
		}
		left := time.Duration((labelSettle - t) * scale * float64(time.Second))
		if known {
			_ = r.obs.AwaitPresent(ctx, count, max(min(50*time.Millisecond, left), time.Millisecond))
		} else {
			r.verbs.pause(ctx, min(50*time.Millisecond, left))
		}
	}
	no := false
	out := stillness{waitedMS: r.wallMS(began), stable: &no}
	if watch != nil {
		out.animating = len(watch.Moving().Tiles) != 0
	}
	return out
}

func (r *labelRun) wallMS(since time.Time) int64 {
	return int64(math.RoundToEven(r.verbs.now().Sub(since).Seconds() * 1000))
}

// restSays is the app's word on whether a node stands still.
type restSays uint8

const (
	// restUnknown: the app cannot tell, or a touch at the node would not reach it.
	restUnknown restSays = iota
	restMoving
	restStill
)

// atRest asks the app whether the node stands still while the screen draws. The app answers for its own views and layers
// (ports.Hit.Rest), so nothing is rendered for the question. The node must have been at rest for labelFresh, so a move the app
// makes itself, without an animation, shows. Where the device's last tap went, the app's word is taken only when it also says that
// everything that tap started is done (tappedLast, pressOver).
func (r *labelRun) atRest(ctx context.Context, w *labelView, node int) restSays {
	r.off = false // it was said of an earlier look, which may have had another target

	if w.up[node].Synthetic != "" { // a hosted view's or the system alert's: not in the app's own tree
		return restUnknown
	}
	last := r.tappedLast(ctx, &w.raw[node])
	r.again = last != nil
	id := w.up[node].ID
	h := w.hit[id] // the look has just asked the same question to pick the node
	ask := w.restTaken || h.Rest == nil || last != nil
	w.restTaken = true
	for range 2 {
		var err error
		asked := r.verbs.now()
		if ask {
			var hits map[observe.NodeID]ports.Hit
			hits, err = r.obs.Hits(ctx, []observe.NodeID{id})
			h = hits[id]
		}
		ask = true
		switch {
		case err != nil || h.Rest == nil || h.Hit == nil || !*h.Hit || !r.pressOver(last, h.Press, asked):
			return restUnknown
		case !*h.Rest:
			r.off = h.Off
			return restMoving
		}
		left := time.Duration(labelFresh*float64(time.Second)) - h.Held
		if left <= 0 {
			return restStill
		}
		r.verbs.pause(ctx, time.Duration(float64(left)*float64(r.o.scale())))
	}
	return restMoving // the pause started its rest again
}

// lastTap is the device's last input when it was a tap: where it went, and when it was handed to the device (0: the record is older
// than this field).
type lastTap struct {
	Target *[2]float64 `json:"target"`
	Kind   string      `json:"kind"`
	SentMS int64       `json:"sent_ms"`
}

// tappedLast is the device's last input when that was a tap inside the node, or nil. What that tap started (a push, a sheet) may not
// have begun yet: the node still stands there, at rest, and would be pressed twice. The app may know that nothing was started
// (pressOver); if it does not, the node's pixels, the press fading, say more.
func (r *labelRun) tappedLast(ctx context.Context, n *observe.Node) *lastTap {
	records := r.o.device.Call.Records
	if records == nil || len(n.Frame) != 4 {
		return nil
	}
	var last lastTap
	if json.Unmarshal(records.LastAction(ctx), &last) != nil || last.Target == nil || last.Kind != "tap" {
		return nil
	}
	x, y := last.Target[0]-n.Frame[0], last.Target[1]-n.Frame[1]
	if x < 0 || y < 0 || x > n.Frame[2] || y > n.Frame[3] {
		return nil
	}
	return &last
}

const (
	// pressNear is how far the finger the app speaks of may be from where the last tap was sent, in points.
	pressNear = 1.5
	// pressSlack is how much longer ago than the last tap was sent that finger may have gone down: less than the time between any two
	// taps, so a tap that still waits in a busy app's queue is never taken for the one before it.
	pressSlack = 30 * time.Millisecond
	// pressLate is how much later than it was sent a finger may have gone down: more, and the clock was set in between.
	pressLate = 2 * time.Second
)

// pressOver reports whether the app says that everything the last tap started is done. The app speaks of the last finger it got, so
// place and time must be those of the tap this core sent. asked is when the question went out. A device whose clock runs slower than
// the host's cannot be compared. What the app says is still coming is kept for the reply. No last tap here: nothing to be over.
func (r *labelRun) pressOver(last *lastTap, press *ports.Press, asked time.Time) bool {
	if last == nil {
		return true
	}
	if press != nil {
		r.pending = press.Coming
	}
	if press == nil || !press.Clear || last.SentMS == 0 || r.o.scale() != 1 {
		return false
	}
	if math.Abs(press.X-last.Target[0]) > pressNear || math.Abs(press.Y-last.Target[1]) > pressNear {
		return false
	}
	since := asked.Sub(time.UnixMilli(last.SentMS))
	return press.Down <= since+pressSlack && press.Down >= since-pressLate
}

// leaving reports whether the app says that a node is on its way out of reach: a page comes or goes, the node moves, or a touch at it
// goes to something else now. No word is no objection, and neither is a cover that was there when the watch began (covered): such a
// node is tapped all the same, and the reply says so.
func leaving(h ports.Hit, covered bool) bool {
	return h.Press != nil && h.Press.Page || h.Rest != nil && !*h.Rest || !covered && h.Hit != nil && !*h.Hit
}

// outlast looks at the screen, where the last tap went, until nothing is on its way there any more, until labelSettle after began at
// most. A target that something has come over is not tapped.
func (r *labelRun) outlast(ctx context.Context, covered bool, began time.Time) (*labelView, int, error) {
	for {
		w, node, err := r.lookAgain(ctx)
		if err != nil {
			return nil, 0, err
		}
		h := w.hit[w.up[node].ID]
		if h.Press != nil {
			r.pending = h.Press.Coming
		}
		r.off = h.Off
		if !leaving(h, covered) {
			return w, node, nil
		}
		if r.late(began) || ctx.Err() != nil {
			if hit := w.hitOf(node); covered || hit == nil || *hit {
				return w, node, nil
			}
			over := w.receiverOf(node)
			failed := notTyped("occluded", service.ClassFailed, nextstep.Frostline("look").Hint("what is in front now; then tap again"),
				"%s came under %s while the tap waited for the screen; nothing was tapped", observe.PyRepr(r.label), over.Class)
			failed.extra = []member{{"covered_by", []receiver{over}}}
			return nil, 0, failed
		}
		count, _ := r.obs.Activity(ctx)
		_ = r.obs.AwaitPresent(ctx, count, restPoll)
	}
}

// touchesOff is what the reply says of a tap that waited to the end for an app that took no touches.
func touchesOff() string {
	return "the app took no touches there for " + strconv.FormatFloat(labelSettle, 'g', 3, 64) + " s (something is still being shown, or it switched them off): the tap may not count"
}

// late reports whether a wait that began then has had all the time a tap by label waits.
func (r *labelRun) late(began time.Time) bool {
	return r.verbs.now().Sub(began).Seconds()/float64(r.o.scale()) >= labelSettle
}

// fireAgain is fire where the last tap went. What that tap started, a page most often, may come until the finger goes down: the pixels
// were watched for a while, and a page that slides in changes the target's own pixels last. So the app is asked once more when all else
// is ready, and if something is on its way the screen is looked at again. stands says the view is still good as far as anybody knows.
func (r *labelRun) fireAgain(ctx context.Context, w *labelView, node int, out *labelReply, stands bool, began time.Time) (Reply, error) {
	hit := w.hitOf(node)
	covered := hit != nil && !*hit
	for asked := false; ; asked = true {
		if !stands {
			var err error
			if w, node, err = r.outlast(ctx, covered, began); err != nil {
				return Reply{}, err
			}
			out.Settle.WaitedMS = r.wallMS(began)
			out.TouchesOff = ""
			if r.off {
				out.TouchesOff = touchesOff()
			}
		}
		r.o.request.Call.Stages.Lap("still")
		r.o.coming = nil
		// a hosted view's or the system alert's node is not the app's to speak of, and after the whole wait a tap goes out as any other
		if w.up[node].Synthetic == "" && (!asked || !r.late(began)) {
			id := w.up[node].ID
			r.o.coming = func(ctx context.Context) bool {
				hits, err := r.obs.Hits(ctx, []observe.NodeID{id})
				if press := hits[id].Press; press != nil {
					r.pending = press.Coming
				}
				return err == nil && leaving(hits[id], covered)
			}
		}
		this := *out
		reply, err := r.fire(ctx, w, node, &this)
		if !errors.Is(err, errComing) {
			return reply, err
		}
		stands = false
	}
}

// settleAndTap waits for the screen under the node to stop moving, takes the node again from the settled screen, and taps it. The
// app is asked first; what it cannot tell, the pixels under the node say. Where the last tap went, what that tap started may come
// while the pixels are watched, so there the app is asked again at the end (fireAgain).
func (r *labelRun) settleAndTap(ctx context.Context, w *labelView, node int) (Reply, error) {
	out := &labelReply{}
	age, told := r.obs.LastChangeAge(ctx)
	coming := func() bool { // the look has asked the app already; most often it says nothing, and the last tap need not be looked up
		press := w.hit[w.up[node].ID].Press
		if press == nil || press.Coming == "" && !press.Page || r.tappedLast(ctx, &w.raw[node]) == nil {
			return false
		}
		r.pending = press.Coming
		return press.Page
	}
	if told && age.Seconds() >= labelQuiet && !r.animationPending(ctx) && !coming() { // still
		r.o.request.Call.Stages.Lap("still")
		return r.fire(ctx, w, node, out)
	}
	began := r.verbs.now()
	for {
		said := r.atRest(ctx, w, node)
		if said == restStill {
			r.verbs.byPixels.Delete(r.o.request.Call.Device)
			yes := true
			out.Settle = settleInfo{WaitedMS: r.wallMS(began), Stable: &yes}
			if r.again {
				return r.fireAgain(ctx, w, node, out, true, began)
			}
			r.o.request.Call.Stages.Lap("still")
			return r.fire(ctx, w, node, out)
		}
		if said == restUnknown || r.late(began) || ctx.Err() != nil {
			break
		}
		count, _ := r.obs.Activity(ctx)
		_ = r.obs.AwaitPresent(ctx, count, restPoll)
		var err error
		if w, node, err = r.lookAgain(ctx); err != nil {
			return Reply{}, err
		}
	}
	if r.off { // to the end of the wait: the tap goes out all the same, as at a target that never stands still
		out.TouchesOff = touchesOff()
	}
	r.verbs.byPixels.Store(r.o.request.Call.Device, true)
	r.again = r.tappedLast(ctx, &w.raw[node]) != nil
	s := r.holdStill(ctx, w, node, began)
	out.Settle = settleInfo{WaitedMS: s.waitedMS, Stable: s.stable}
	out.TargetAnimating = s.animating && s.stable != nil && !*s.stable
	stands := s.stable != nil && *s.stable && (s.spansLook || r.unchanged(ctx)) // still since before the look: its view stands
	if r.again {
		return r.fireAgain(ctx, w, node, out, stands, began)
	}
	if !stands {
		var err error
		if w, node, err = r.lookAgain(ctx); err != nil {
			return Reply{}, err
		}
	}
	r.o.request.Call.Stages.Lap("still")
	return r.fire(ctx, w, node, out)
}

// lost refuses a tap whose target was on the screen and is not in the newest look: where it stood before is no place to tap.
func (r *labelRun) lost(found *service.Found) error {
	return notTyped("not-found", service.ClassNotFound, nextstep.Frostline("look").Hint("the visible labels; then tap again"),
		"%s was on the screen and was not found again when the tap was due; nothing was tapped", observe.PyRepr(r.label)).searched(found.Screen.Cut, r.label)
}

// labelGone is how long a target that was on the screen may be missing from it, in app seconds: a transition can hide it for a moment.
const labelGone = 1.0

// lookAgain takes the node from a fresh look of the screen.
func (r *labelRun) lookAgain(ctx context.Context) (*labelView, int, error) {
	found, fresh, err := r.look(ctx, labelGone, 0)
	if err != nil {
		return nil, 0, err
	}
	if len(found.Hits) == 0 {
		return nil, 0, r.lost(&found)
	}
	pool := r.candidates(ctx, r.obs, fresh, found.Hits, r.keep)
	keyboards := fresh.keyboardViews()
	pool = slices.DeleteFunc(pool, func(i int) bool { return fresh.covering(i, keyboards) })
	if len(pool) == 0 {
		failed := notTyped("occluded", service.ClassFailed, nextstep.OfKind("occluded", ""),
			"%s moved under the keyboard before the tap", observe.PyRepr(r.label))
		failed.extra = []member{{"covered_by", []map[string]string{{"cls": "keyboard"}}}}
		return nil, 0, failed
	}
	return fresh, r.pick(fresh, pool), nil
}

// unchanged reports whether the display has presented no frame since the call's first look of the screen.
func (r *labelRun) unchanged(ctx context.Context) bool {
	count, known := r.obs.Activity(ctx)
	return known && r.shownKnown && count == r.shown
}

// animationPending reports whether QuartzCore says an animation runs.
func (r *labelRun) animationPending(ctx context.Context) bool { return r.obs.AnimationPending(ctx) }

// StatusBar is how tall the status bar of a device is, in points: what its device profile says, 0 when that is not known.
type StatusBar func(ctx context.Context, device model.DeviceID) float64

// pressSteps is the press: down at the point for the hold, then up; a hold the control socket cannot press is a plan of one
// finger's keep-alive frames.
func pressSteps(w *labelView, x, y float64, hold int64) ([]gesture.Step, error) {
	if hold <= controlHoldMS {
		return []gesture.Step{{Kind: gesture.Down, X: x, Y: y, Delay: uint32(max(hold, 0))}, {Kind: gesture.Up, X: x, Y: y}}, nil //nolint:gosec // within 10 s
	}
	path := []gesture.Sample{{TMS: 0, X: x, Y: y}, {TMS: float64(hold), X: x, Y: y}}
	steps, _, err := gesture.FitFingers([][]gesture.Sample{path}, gesture.DefaultFrameMS, float64(w.screen.Geometry.Width), float64(w.screen.Geometry.Height))
	return steps, asRefusal(err)
}
