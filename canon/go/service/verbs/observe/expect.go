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
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const (
	expectTimeoutS    = 10.0
	expectNavChanges  = 2
	expectPixelPeriod = 50 * time.Millisecond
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
	e, refused, ok := v.prepare(ctx, c, r, want)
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
	run       *run
	obs       ports.Observer
	step      string
	visible   []string
	gone      []string
	pixels    []observe.PixelSpec
	watch     *observe.ActivityWatch
	epoch     time.Time
	baseNodes []observe.Node
	// baseLocator is the screen --navigated compares with, baseCut what was not read of it, and moving a region that kept moving
	// since: it is left out of both.
	baseLocator []locator.Node
	baseCut     *observe.TreeCut
	moving      *model.Rect
	// there are the visible labels that one pass over the screen has shown, in one look or in several.
	there       map[string]bool
	timeout     float64
	width       int
	height      int
	contains    bool
	change      bool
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
		out = append(out, "the screen changes")
	}
	if e.navigated {
		out = append(out, navigatedWanted)
	}
	return out
}

// arm notes what the screen is now, before the action the expectation is about.
func (e *expectation) arm(ctx context.Context) *service.Failure {
	if e.change {
		// The activity signal (a prepared CA update damaged the content), never a frame: a blinking caret or a spinner is not a change.
		e.epoch = e.run.clock.Now()
		e.watch = observe.NewActivityWatch(int64(e.width), int64(e.height))
		e.feed(ctx)
		age, known := e.obs.LastChangeAge(ctx)
		e.busy = known && age < activityBusy
	}
	if e.navigated {
		screen, err := e.obs.Read(ctx, false)
		if err != nil {
			return readFailure(err)
		}
		e.baseNodes, e.baseLocator, e.baseCut = screen.Nodes, screen.Locator, screen.Cut
	}
	return nil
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

// searches says that all it wants of the tree is there to be found; "gone" and "another screen" are said of a whole screen.
func (e *expectation) searches() bool { return len(e.visible) != 0 && len(e.gone) == 0 && !e.navigated }

// notes the wanted labels that a look shows. rest: it goes on where the last one stopped, so what that one showed stands.
func (e *expectation) notes(nodes []observe.Node, rest bool) {
	if !rest || e.there == nil {
		e.there = map[string]bool{}
	}
	for _, v := range e.visible {
		if len(observe.MatchWithSubstring(nodes, v, e.contains)) != 0 {
			e.there[v] = true
		}
	}
}

func (e *expectation) unmet(ctx context.Context, screen *ports.Screen, deadline time.Time) []string {
	nodes := screen.Nodes
	var out []string
	for _, v := range e.visible {
		if !e.there[v] {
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
			f.With("truncated", encode(true)).Set("next", encode(cut.SearchNext(quote(v))))
			return
		}
	}
	for _, g := range e.gone {
		if cut != nil && slices.Contains(unmet, cut.NotProven(g)) {
			f.With("truncated", encode(true)).Set("next", encode(cut.GoneNext("frostline expect --gone "+quote(g)+containsFlag(e.contains))))
			return
		}
	}
	if slices.Contains(unmet, e.navUnproven(cut)) {
		f.With("truncated", encode(true)).Set("next", encode(navUnprovenNext))
	}
}

// navUnprovenNext does not say "again": --navigated compares with the screen it finds when it starts, which may be the new one now.
const navUnprovenNext = `frostline look   (which screen this is); a label of the new screen is the surer check: frostline expect --visible "LABEL"`

// containsFlag is the --contains of a command that asks the same question again.
func containsFlag(contains bool) string {
	if contains {
		return " --contains"
	}
	return ""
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
	deadline := t0.Add(time.Duration(e.timeout * n * float64(time.Second)))
	needTree := len(e.visible) != 0 || len(e.gone) != 0 || e.navigated
	tw := newTreeWait(e.obs, clock, 300*time.Millisecond)
	tw.deadline = deadline
	if e.afterInput {
		tw.quick = inputReads
	}
	if e.searches() {
		tw.reader = readerNumber()
	}
	changed := !e.change
	var nodes []observe.Node
	var baseline []observe.Node
	var unmet []string
	var screen ports.Screen
	haveScreen := false
	seen := newObject()
	for {
		if !changed {
			e.feed(ctx)
			changed = e.watch.Changed()
		}
		unmet = unmet[:0]
		if needTree {
			read, err := tw.read(ctx, false, false)
			switch {
			case err == nil:
				e.notes(read.Nodes, read.Cut.IsRest())
				screen, nodes, haveScreen = tw.top, tw.top.Nodes, true
			case ctx.Err() != nil || clock.Now().Before(deadline) || !isTimeout(err):
				return nil, readFailure(err)
				// Else the expectation's own deadline cut this read off: the answer is what the last screen read showed.
			}
			if baseline == nil {
				baseline = nodes
			}
			if haveScreen {
				unmet = append(unmet, e.unmet(ctx, &screen, deadline)...)
			} else {
				unmet = append(unmet, unreadScreen)
			}
		}
		if len(e.pixels) != 0 {
			frame, err := e.obs.Frame(ctx)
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
			unmet = append(unmet, "the screen changes")
		}
		if e.navigated && haveScreen {
			if why := e.notMoved(&screen); why != "" {
				unmet = append(unmet, why)
			}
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
			break
		}
		remaining := deadline.Sub(clock.Now())
		switch {
		case needTree:
			tw.pause(ctx, remaining)
		default:
			if count, known := e.obs.Activity(ctx); known {
				_ = e.obs.AwaitPresent(ctx, count, min(remaining, expectPixelPeriod))
			} else {
				_ = clock.Wait(ctx, min(remaining, expectPixelPeriod))
			}
		}
	}
	f := e.failure(ctx, t0, nodes, baseline, unmet, screen.Cut, ownerOnly, needTree)
	e.tell(f, unmet, screen.Cut)
	return nil, f
}

const navigatedWanted = "another screen (navigated)"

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
	return locator.NavProven(&was, &now, expectNavChanges, e.baseCut == nil, screen.Cut == nil) == ""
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
	ownerOnly, needTree bool) *service.Failure {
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
	f := fail("expectation", observe.ExpectationMessage(e.step, e.wanted(), fmt.Sprintf("%g", e.timeout), unmet, e.visible, labels, cut)).With("step", encode(e.step)).With("expected", encode(e.wanted())).With("unmet", encode(unmet)).With("first_unmet", encode(truncateText(unmet[0], 120))).With("screen", encode(screenObject)).With("waited_app_ms", encode(int64(math.RoundToEven(e.timeout*1000)))).With("waited_wall_ms", encode(clock.Now().Sub(t0).Milliseconds())).With("time_scale", encode(r.scale))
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
		f.Set("evidence_error", encode("evidence not saved: "+truncateText(err.Error(), 280)))
		return
	}
	f.Set("image_reason", encode("failed-expectation"))
	if ownerOnly {
		f.Set("png_b64", encode(base64.StdEncoding.EncodeToString(png)))
		return
	}
	stem := e.run.clock.Now().UTC().Format("150405") + "-" + truncateText(evidenceStep.ReplaceAllString(e.step, "_"), 40)
	path, err := e.obs.KeepEvidence(stem+".png", png)
	if err != nil {
		f.Set("evidence_error", encode("evidence not saved: "+truncateText(err.Error(), 280)))
		return
	}
	f.Set("screenshot", encode(path))
	tree, err := e.obs.KeepEvidence(stem+".tree.json", treeJSON(nodes))
	if err != nil {
		f.Set("evidence_error", encode("evidence not saved: "+truncateText(err.Error(), 280)))
		return
	}
	f.Set("tree", encode(tree))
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
