package observeverbs

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"slices"
	"strings"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const (
	expectTimeoutS    = 10.0
	expectNavChanges  = 2
	expectPixelPeriod = 50 * time.Millisecond
	// lookPatience is how long the looks before an input are waited for: the display of a busy machine can leave every request for a frame
	// unanswered for seconds.
	lookPatience = 5 * time.Second
	// unreadScreen is the unmet entry when the time ran out before any read after the arm answered: nothing is known about
	// the screen, so no condition on it counts as holding (--gone would hold on no labels).
	unreadScreen = "the screen could not be read before the timeout"
)

// expect stops a drive here unless the screen is what the next step assumes: labels visible or gone, pixels of a colour, the screen
// changed, or another screen. An unmet expectation is a failure (exit 16) with the screenshot and tree of what was there instead.
func (v *Verbs) expect(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "expect")
	args, ok := service.TypedArguments(c.Args).(*schema.ExpectArgs)
	if !ok {
		return r.failed(fail("usage", "invalid expect arguments")), nil
	}
	if f := expectUsage(r, args); f != nil {
		return r.failed(f), nil
	}
	want := &service.Conditions{Visible: args.Visible, Gone: args.Gone, Pixel: args.Pixel, Timeout: args.Timeout, Step: args.Step,
		Contains: flag(args.Contains), Change: flag(args.Change), Navigated: flag(args.Navigated), AllowUnread: flag(args.AllowUnread)}
	e, refused, ok := v.prepare(ctx, c, r, want, true)
	if !ok {
		return refused, nil
	}
	answer, f := e.check(ctx, c.RunOwnerOnly)
	if f != nil {
		return r.failed(f), nil
	}
	if err := e.obs.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	return r.finish(answer.set("ok", true)), nil
}

type expectation struct { //nolint:govet // read order
	run     *run
	obs     ports.Observer
	step    string
	visible []string
	gone    []string
	pixels  []observe.PixelSpec
	watch   *observe.ActivityWatch
	epoch   time.Time
	// picture is what --change compares the screen with, nil when none was drawn (the activity record alone judges then); looked is the last
	// look, lookedAt the activity count it was made at, and armedAt the count before the input. drawn says that the input's own settle saw the picture change.
	picture   *observe.PictureChange
	looked    []uint32
	lookedAt  uint64
	armedAt   uint64
	drawn     bool
	baseNodes []observe.Node
	// baseLocator is the screen --navigated compares with, baseCut what was not read of it, and moving a region that kept moving
	// since: it is left out of both.
	baseLocator []locator.Node
	baseCut     *observe.TreeCut
	moving      *model.Rect
	timeout     float64
	width       int
	height      int
	contains    bool
	change      bool
	// fromNow says that no input comes: a change is one from the moment the command began, the looks before the watch included, and they
	// are a part of its time.
	fromNow     bool
	navigated   bool
	allowUnread bool
	// busy says the display had changed in the 50 ms before the watch began: a screen already moving makes "it changed" prove little.
	busy bool
	// afterInput says an input was just sent: its effect is on its way, so the first reads that miss read again at the
	// display's next frame rather than after the read's own gap.
	afterInput bool
}

// inputReads is how many reads after an input's first may follow the one before at the display's next frame: the effect of a
// tap or a key shows in its first frames, and a tree that does not show it yet is read again then (a gap of 300-500 ms
// otherwise, at FlowProbe's 30 ms reads).
const inputReads = 3

// activityBusy is how recently the display must have changed, when the watch begins, for the reply to say the screen was moving.
const activityBusy = 50 * time.Millisecond

// alreadyChangingNote is what a met "the screen changes" says when the screen was moving before the watch began.
const alreadyChangingNote = `the screen was already changing before the action, so "the screen changes" proves little here: wait-stable first, or expect a label`

func (e *expectation) wanted() []string {
	var out []string
	for _, v := range e.visible {
		out = append(out, "visible "+observe.PyRepr(v))
	}
	for _, g := range e.gone {
		out = append(out, "gone "+observe.PyRepr(g))
	}
	for i := range e.pixels {
		out = append(out, "pixel "+e.pixels[i].Text)
	}
	if e.change {
		out = append(out, screenChanges)
	}
	if e.navigated {
		out = append(out, navigatedWanted)
	}
	return out
}

// arm notes what the screen is now, before the action the expectation is about.
func (e *expectation) arm(ctx context.Context) *service.Failure {
	if e.change {
		// The activity signal (a prepared CA update damaged the content) says when to look, and the picture whether it changed (changedNow).
		if !e.fromNow {
			e.lookBefore(ctx, lookPatience)
		}
		e.epoch = e.run.clock.Now()
		e.watch = observe.NewActivityWatch(int64(e.width), int64(e.height))
		e.feed(ctx)
		e.armedAt = e.watch.Count()
		age, known := e.obs.LastChangeAge(ctx)
		e.busy = known && age < activityBusy
		if e.fromNow {
			e.lookBefore(ctx, min(lookPatience, time.Duration(e.timeout/2*float64(time.Second))))
			if e.picture != nil {
				e.picture.FromFirst()
			}
		}
	}
	if e.navigated {
		began := e.run.clock.Now()
		watched, stop := e.obs.App().While(ctx)
		defer stop()
		screen, err := e.obs.Read(watched, false)
		if err != nil {
			if end := endedApp(ctx, &watched, e.obs); end != nil {
				f := e.appEnded(end, began, nil, false)
				f.Class = service.ClassTimeout // this read's own time, not the expectation's, is what ran out for an app that was gone
				return f
			}
			return readFailure(err)
		}
		e.baseNodes, e.baseLocator, e.baseCut = screen.Nodes, screen.Locator, screen.Cut
	}
	return nil
}

// lookBefore keeps the picture before the input, and which of its tiles move. A screen where nothing was drawn for CaretStands needs one
// look, when that still holds after it: a busy machine may have drawn no spinner for so long, and the look draws it. Else, and where it
// cannot be told, the screen is watched for LookBefore: the record's boxes do not name what moves, beside a tab bar's glass each is the
// whole screen. When too few frames come, what differs later must stand; without any there is no picture.
func (e *expectation) lookBefore(ctx context.Context, patience time.Duration) {
	clock := e.run.clock
	still := func() bool {
		rest, told := e.obs.LastChangeAge(ctx)
		return told && rest.Seconds() >= observe.CaretStands
	}
	watched, stop := e.obs.App().While(ctx)
	defer stop()
	began := clock.Now()
	for end := began.Add(patience * time.Duration(e.run.scale)); watched.Err() == nil && clock.Now().Before(end); {
		rested := still()
		if frame, _, err := e.obs.Tiles(watched, false); err == nil {
			if e.picture == nil {
				e.picture = observe.NewPictureChange(frame.Tiles, min(observe.CaretStands, max(observe.LookBefore, e.timeout/2)))
			}
			if e.picture.Before(clock.Now().Sub(began).Seconds()/float64(e.run.scale), frame.Tiles) {
				return
			}
			if rested && still() {
				e.picture.Watched()
				return
			}
		} else if _, known := e.obs.Activity(watched); !known {
			return // there is no display to wait for
		}
		if clock.Wait(watched, expectPixelPeriod) != nil {
			return
		}
	}
}

// replay gives the activity watch the records the input's settle read, at the times they were read. The record keeps only the
// last update's box, so a watch fed only after the input answered judges the settle's whole change by its last box: one it never
// counts (no region, a caret-sized box, the status rows) lost the change (RN-CORPUS-1207: Joplin's FAB, "the screen changes: not
// met" beside effect.screen_changed: true).
func (e *expectation) replay(seen []service.ActivitySample) {
	if !e.change {
		return
	}
	now := e.run.clock.Now()
	for i := range seen {
		e.watch.Feed(now.Add(-seen[i].Ago).Sub(e.epoch).Seconds(), &seen[i].Read)
	}
}

// feed gives the activity watch the display's record as it is now.
func (e *expectation) feed(ctx context.Context) {
	record, known := e.obs.ActivityRecord(ctx)
	var read *observe.ActivityRead
	if known {
		read = &record
	}
	e.watch.Feed(e.run.clock.Now().Sub(e.epoch).Seconds(), read)
}

// changedNow says whether the screen has changed since arm. The activity record tells what was damaged, not what looks different: a tab
// bar's glass moves under every touch, one on an empty place too, and damages the whole screen without changing a pixel. So the record
// says when to look and the picture whether it changed. Every update is a reason to look, whatever its box: the record keeps only the
// last one's, which may be the clock's after a button changed, or a spinner's that the input made appear. Without a picture the record
// alone judges.
func (e *expectation) changedNow(ctx context.Context) bool {
	e.feed(ctx)
	if e.picture == nil {
		return e.watch.Changed()
	}
	if e.watch.Count() == e.armedAt {
		return false
	}
	still := e.picture.Still()
	if e.drawn && still { // by the settle's word, which a caret has too
		return true
	}
	// Beside something that moved before, a look is never used twice: that nothing was drawn since may be the machine's doing.
	if count := e.watch.Count(); e.looked == nil || count != e.lookedAt || !still {
		frame, _, err := e.obs.Tiles(ctx, false)
		if err != nil {
			return false // not sure: look again
		}
		e.looked, e.lookedAt = frame.Tiles, count
	}
	return e.picture.Feed(e.run.clock.Now().Sub(e.epoch).Seconds()/float64(e.run.scale), e.looked)
}

// pause waits for the next read of the labels, and says whether the screen has changed by then. Beside something that moved before the
// input the picture is looked at all the while: the reads are further apart than StandGap, and nothing would ever be seen to stand.
func (e *expectation) pause(ctx context.Context, tw *treeWait, deadline time.Time, changed bool) bool {
	for {
		now := e.run.clock.Now()
		remaining := deadline.Sub(now)
		if changed || e.picture == nil || e.picture.Still() {
			tw.pause(ctx, remaining)
			return changed
		}
		tw.pause(ctx, min(remaining, expectPixelPeriod))
		changed = e.changedNow(ctx)
		count, known := e.obs.Activity(ctx)
		if now = e.run.clock.Now(); changed || ctx.Err() != nil || !now.Before(deadline) || tw.due(now, count, known) {
			return changed
		}
	}
}

// searches says that one label is all it wants. Only then may a look go on where the last one stopped: what is wanted together must
// be there in one look, and "gone" and "another screen" are said of a whole screen.
func (e *expectation) searches() bool {
	return len(e.visible) == 1 && len(e.gone) == 0 && len(e.pixels) == 0 && !e.navigated && !e.change
}

// unmet says what of the labels does not hold. screen is the last look from the top; newest are the nodes of the last look, which of a
// search may be the rest of that screen.
func (e *expectation) unmet(ctx context.Context, screen *ports.Screen, newest []observe.Node, deadline time.Time) []string {
	nodes := screen.Nodes
	var out []string
	for _, v := range e.visible {
		if len(observe.MatchWithSubstring(newest, v, e.contains)) == 0 {
			out = append(out, "visible "+observe.PyRepr(v))
		}
	}
	for _, g := range e.gone {
		switch {
		case len(e.shown(ctx, nodes, observe.MatchNodes(nodes, g, e.contains), deadline)) != 0:
			out = append(out, "gone "+observe.PyRepr(g))
		case screen.Cut != nil && !e.allowUnread:
			out = append(out, screen.Cut.NotProven(g)) // a check that is not sure must not pass
		}
	}
	return out
}

// tell adds to the failure what of the screen was not read and how to look again, when an entry depends on it.
func (e *expectation) tell(f *service.Failure, unmet []string, cut *observe.TreeCut) {
	if cut == nil && e.baseCut == nil {
		return
	}
	for _, v := range e.visible {
		if cut != nil && slices.Contains(unmet, "visible "+observe.PyRepr(v)) {
			f.With("truncated", encode(true)).Step = cut.SearchStep(v)
			return
		}
	}
	for _, g := range e.gone {
		if cut != nil && slices.Contains(unmet, cut.NotProven(g)) {
			f.With("truncated", encode(true)).Step = cut.GoneStep(goneAgain(g, e.contains))
			return
		}
	}
	if slices.Contains(unmet, e.navUnproven(cut)) {
		f.With("truncated", encode(true)).Step = navUnprovenStep()
	}
}

// navUnprovenStep does not say "again": --navigated compares with the screen it finds when it starts, which may be the new one now.
func navUnprovenStep() nextstep.Step {
	return nextstep.Frostline("look").Hint("which screen this is; a label of the new screen is the surer check, with `expect --visible`")
}

// goneHitLimit is how many matches of a gone label one check asks the hit test about; the rest count as shown.
const goneHitLimit = 64

// shown is the matches look lists: it asks the app's hit test about them (the tree read has no hit answers), within the
// expectation's deadline, and leaves out the ones look calls covered (observe.Covered). A match the hit test does not answer for,
// or a failed hit test, counts as shown.
func (e *expectation) shown(ctx context.Context, nodes []observe.Node, hits []int, deadline time.Time) []int {
	var ids []observe.NodeID
	for _, i := range hits {
		if i < len(nodes) && nodes[i].Synthetic == "" && nodes[i].Hit == nil && len(ids) < goneHitLimit {
			ids = append(ids, nodes[i].ID)
		}
	}
	if len(ids) == 0 {
		return hits
	}
	hitCtx, cancel := context.WithDeadline(ctx, deadline)
	defer cancel()
	answers, err := e.obs.Hits(hitCtx, ids)
	if err != nil {
		return hits
	}
	kept := hits[:0:0]
	for _, i := range hits {
		if i >= len(nodes) {
			kept = append(kept, i)
			continue
		}
		n := nodes[i]
		if n.Hit == nil {
			n.Hit = answers[n.ID].Hit
		}
		if !observe.Covered(&n) {
			kept = append(kept, i)
		}
	}
	return kept
}

// check waits, in app time, until everything expected holds; it is the failure with the evidence when it does not.
func (e *expectation) check(ctx context.Context, ownerOnly bool) (*object, *service.Failure) {
	r, clock := e.run, e.run.clock
	n := float64(r.scale)
	t0 := clock.Now()
	if e.fromNow && e.change {
		t0 = e.epoch
	}
	deadline := t0.Add(time.Duration(e.timeout * n * float64(time.Second)))
	needTree := len(e.visible) != 0 || len(e.gone) != 0 || e.navigated
	tw := newTreeWait(e.obs, clock, 300*time.Millisecond)
	tw.deadline = deadline
	if e.afterInput {
		tw.quick = inputReads
	}
	if e.searches() {
		tw.reader = readerNumber(clock.Now())
	}
	changed := !e.change
	var nodes, newest []observe.Node
	var baseline []observe.Node
	var unmet []string
	var screen ports.Screen
	var still time.Duration // for how long nothing on the display had changed at the end
	haveScreen := false
	seen := newObject()
	watched, stop := e.obs.App().While(ctx)
	defer stop()
	for {
		if end := endedApp(ctx, &watched, e.obs); end != nil {
			return nil, e.appEnded(end, t0, nodes, changed)
		}
		changed = changed || e.changedNow(watched)
		unmet = unmet[:0]
		if needTree {
			read, err := tw.read(watched, false, false)
			switch {
			case err == nil:
				screen, nodes, newest, haveScreen = tw.top, tw.top.Nodes, read.Nodes, true
			case ports.AppIsGone(ctx, watched):
				continue
			case ctx.Err() != nil || clock.Now().Before(deadline) || !isTimeout(err):
				return nil, readFailure(err)
				// Else the expectation's own deadline cut this read off: the answer is what the last screen read showed.
			}
			if baseline == nil {
				baseline = nodes
			}
			if haveScreen {
				unmet = append(unmet, e.unmet(watched, &screen, newest, deadline)...)
			} else {
				unmet = append(unmet, unreadScreen)
			}
		}
		if len(e.pixels) != 0 {
			frame, err := e.obs.Frame(watched)
			for i := range e.pixels {
				holds, saw := false, "no frame"
				if err == nil {
					holds, saw = e.pixels[i].Look(frame.RGBA, frame.Width)
				}
				seen.set(e.pixels[i].Text, saw)
				if !holds {
					unmet = append(unmet, fmt.Sprintf("pixel %s (%s)", e.pixels[i].Text, saw))
				}
			}
		}
		if !changed {
			unmet = append(unmet, screenChanges)
		}
		if e.navigated && haveScreen {
			if why := e.notMoved(&screen); why != "" {
				unmet = append(unmet, why)
			}
		}
		if len(unmet) != 0 && ports.AppIsGone(ctx, watched) {
			continue // what could not be read then is no answer about the screen
		}
		if len(unmet) == 0 {
			waited := clock.Now().Sub(t0)
			out := newObject().set("met", e.wanted()).set("step", e.step).
				set("waited_app_ms", int64(math.RoundToEven(float64(waited.Milliseconds())/n))).set("waited_wall_ms", waited.Milliseconds())
			if len(seen.keys) != 0 {
				out.set("pixels", seen)
			}
			var notes []string
			if e.change && e.busy {
				notes = append(notes, alreadyChangingNote)
			}
			if len(e.gone) != 0 && screen.Cut != nil {
				notes = append(notes, acceptedUnread(screen.Cut))
				out.set("truncated", true)
			}
			if e.navigated && e.allowUnread && e.notProven(&screen) {
				notes = append(notes, e.unreadOf(screen.Cut)+", so it may be the same screen ("+observe.AllowUnread+" accepts that)")
				out.set("truncated", true)
			}
			if notes != nil {
				out.set("note", strings.Join(notes, "; "))
			}
			return out, nil
		}
		if !clock.Now().Before(deadline) || ctx.Err() != nil {
			if age, told := e.obs.LastChangeAge(ctx); told {
				still = age
			}
			break
		}
		remaining := deadline.Sub(clock.Now())
		switch {
		case needTree:
			changed = e.pause(watched, tw, deadline, changed)
		default:
			if count, known := e.obs.Activity(ctx); known {
				_ = e.obs.AwaitPresent(watched, count, min(remaining, expectPixelPeriod))
			} else {
				_ = clock.Wait(watched, min(remaining, expectPixelPeriod))
			}
		}
	}
	f := e.failure(ctx, t0, nodes, baseline, unmet, screen.Cut, ownerOnly, needTree, still)
	e.tell(f, unmet, screen.Cut)
	return nil, f
}

// appEnded is the failed expectation of an app that ended: nothing more can come true, there is no screen to show for it, and what was
// wanted is not met, a label that was to go included (the whole app went). Its fields are the failed expectation's.
func (e *expectation) appEnded(end *ports.AppEnd, t0 time.Time, nodes []observe.Node, changed bool) *service.Failure {
	r := e.run
	waited := r.clock.Now().Sub(t0)
	appS := waited.Seconds() / float64(r.scale)
	unmet := e.wanted()
	if changed && e.change {
		unmet = slices.DeleteFunc(unmet, func(w string) bool { return w == screenChanges })
	}
	unmet = append(unmet, observe.ReadAppEnd(end.Record).Text("the app ended"))
	said := observe.Unmet{Step: e.step, Wanted: e.wanted()}
	f := fail("expectation", said.Ended(endedText(end, appS))).
		With("step", encode(e.step)).With("expected", encode(e.wanted())).With("unmet", encode(unmet)).
		With("first_unmet", encode(truncateText(unmet[0], 120))).With("screen", encode(newObject().set("labels", []string{}).set("diff", nil))).
		With("waited_app_ms", encode(int64(math.RoundToEven(appS*1000)))).With("waited_wall_ms", encode(waited.Milliseconds())).
		With("time_scale", encode(r.scale)).With("stopped_early", encode(true)).With("visible", encode([]string{})).
		With("evidence_error", encode("evidence not saved: the app has ended"))
	if last := observe.VisibleNames(nodes, 40); len(last) != 0 {
		f.Set("last_visible", encode(last)) // the last screen that was read, while the app still ran
	}
	return withEnd(f, end)
}

const (
	navigatedWanted = observe.WantsNavigated
	screenChanges   = observe.WantsChange
)

// notMoved is the unmet entry of --navigated when screen is not another one than the one armed on, or "". A part of either that
// was not read makes the two differ on one and the same screen: then it says that nothing is proven.
func (e *expectation) notMoved(screen *ports.Screen) string {
	was, now := e.places(screen)
	switch {
	case locator.NavChanged(&was, &now, expectNavChanges) == "":
		return navigatedWanted
	case !e.allowUnread && e.notProven(screen):
		return e.navUnproven(screen.Cut)
	}
	return ""
}

// notProven says that what was not read of the two screens may be all that is different.
func (e *expectation) notProven(screen *ports.Screen) bool {
	was, now := e.places(screen)
	return locator.NavProven(&was, &now, expectNavChanges, service.NavEvidence(e.baseCut, screen.Cut)) == ""
}

func (e *expectation) places(screen *ports.Screen) (was, now locator.NavSnapshot) {
	return locator.NavOf(locator.Outside(e.baseLocator, e.moving)), locator.NavOf(locator.Outside(screen.Locator, e.moving))
}

// unreadOf says what was not read: of the screen now (cut), else of the one before.
func (e *expectation) unreadOf(cut *observe.TreeCut) string {
	if cut != nil {
		return "now, " + cut.Unread()
	}
	return "before, " + e.baseCut.Unread()
}

func (e *expectation) navUnproven(cut *observe.TreeCut) string {
	return navigatedWanted + " (not proven: " + e.unreadOf(cut) + ")"
}

var evidenceStep = regexp.MustCompile(`[^A-Za-z0-9_.-]+`)

// failure is the failed expectation: what was wanted, what was not met with the labels nearest to it, the screen, and its picture.
func (e *expectation) failure(ctx context.Context, t0 time.Time, nodes, baseline []observe.Node, unmet []string, cut *observe.TreeCut,
	ownerOnly, needTree bool, still time.Duration) *service.Failure {
	r, clock := e.run, e.run.clock
	if !needTree {
		nodes = nil
		if read, err := e.obs.Read(ctx, false); err == nil {
			nodes = read.Nodes
		}
	}
	limit := 40
	label := func(list []observe.Node) []observe.Node {
		summary := observe.SummarizeLabels(list, observe.LabelOptions{Limit: &limit, Width: e.width, Height: e.height})
		rows := make([]observe.Node, len(summary.Labels))
		visible := true
		for i := range summary.Labels {
			frame := make([]float64, len(summary.Labels[i].Frame))
			for j, f := range summary.Labels[i].Frame {
				frame[j] = float64(f)
			}
			rows[i] = observe.Node{Visible: &visible, Label: summary.Labels[i].Label, Frame: frame}
		}
		return rows
	}
	public := label(nodes)
	labels := make([]string, len(public))
	for i := range public {
		labels[i] = public[i].Label
	}
	var diff any
	if baseline != nil {
		d := observe.Diff(label(baseline), public)
		names := func(rows []observe.DiffRow) []string {
			out := []string{}
			for _, row := range rows[:min(len(rows), 40)] {
				out = append(out, row.Label)
			}
			return out
		}
		diff = newObject().set("added", names(d.Added)).set("removed", names(d.Removed)).set("changed", names(d.Changed))
	}
	screenObject := newObject().set("labels", labels).set("diff", diff)
	// A forward that is down is the likeliest reason a screen did not turn up: it is named, and counts as unmet.
	down := e.obs.ForwardsDown(ctx)
	unmet = append(unmet, down...)
	said := observe.Unmet{Step: e.step, Wanted: e.wanted(), Items: unmet, Visible: e.visible, Labels: labels, Cut: cut, WaitedS: e.timeout,
		StillS: still.Seconds() / float64(r.scale), Scale: r.scale}
	f := fail("expectation", said.Message()).With("step", encode(e.step)).With("expected", encode(e.wanted())).With("unmet", encode(unmet)).
		With("first_unmet", encode(truncateText(unmet[0], 120))).With("screen", encode(screenObject)).
		With("waited_app_ms", encode(int64(math.RoundToEven(e.timeout*1000)))).With("waited_wall_ms", encode(clock.Now().Sub(t0).Milliseconds())).
		With("time_scale", encode(r.scale))
	if closest := said.Closest(); len(closest) != 0 {
		f.Set("closest", encode(closest))
	}
	if still > 0 {
		f.Set("still_app_ms", encode(int64(math.RoundToEven(said.StillS*1000))))
	}
	e.evidence(ctx, f, nodes, labels, ownerOnly)
	if len(down) != 0 {
		f.Set("forward_down", encode(down))
	}
	return f
}

// evidence adds what was on screen: its labels, and the screenshot and tree as files in the run's expect folder; a run that is the
// owner's alone carries the screenshot inline instead, for code mode to attach. A saved screenshot is named, never inlined: agents
// read this answer, and a base64 picture is ~55 KB of it. It never hides the failure itself.
func (e *expectation) evidence(ctx context.Context, f *service.Failure, nodes []observe.Node, labels []string, ownerOnly bool) {
	f.Set("visible", encode(labels))
	png, err := e.obs.PNG(ctx)
	if err != nil {
		evidenceLost(f, err)
		return
	}
	f.Set("image_reason", encode("failed-expectation"))
	if ownerOnly {
		f.Set("png_b64", encode(base64.StdEncoding.EncodeToString(png)))
		f.After = append(f.After, "  Screenshot:  no file is kept for an agent's session; the answer has the picture with --json (png_b64)")
		return
	}
	stem := e.run.clock.Now().UTC().Format("150405") + "-" + truncateText(evidenceStep.ReplaceAllString(e.step, "_"), 40)
	path, err := e.obs.KeepEvidence(stem+".png", png)
	if err != nil {
		evidenceLost(f, err)
		return
	}
	f.Set("screenshot", encode(path))
	f.After = append(f.After, "  Screenshot:  "+path)
	tree, err := e.obs.KeepEvidence(stem+".tree.json", treeJSON(nodes))
	if err != nil {
		evidenceLost(f, err)
		return
	}
	f.Set("tree", encode(tree))
}

// evidenceLost says that a file of the evidence could not be kept, and why.
func evidenceLost(f *service.Failure, err error) {
	const lost = "vidence not saved: "
	why := truncateText(err.Error(), 280)
	f.Set("evidence_error", encode("e"+lost+why))
	f.After = append(f.After, "  E"+lost+why)
}

// treeJSON is the nodes as the observer wrote them, as one JSON list.
func treeJSON(nodes []observe.Node) []byte {
	var out strings.Builder
	out.WriteByte('[')
	for i := range nodes {
		if i != 0 {
			out.WriteString(", ")
		}
		raw := nodes[i].Raw
		if len(raw) == 0 {
			raw, _ = json.Marshal(&nodes[i])
		}
		out.Write(raw)
	}
	out.WriteByte(']')
	return []byte(out.String())
}
