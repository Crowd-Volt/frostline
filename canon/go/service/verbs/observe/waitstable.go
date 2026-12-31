package observeverbs

import (
	"context"
	"errors"
	"fmt"
	"math"
	"slices"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// The frame sampling of a still-screen wait: at most this many frames a second (a capture asks the app for a fresh frame, so nothing
// is drawn before the wait, between its samples or after it ends), and four misses in a row end it.
const (
	sampleHz     = 15
	sampleMisses = 4
)

// waitStable waits until the screen has stopped changing: every tile unchanged for ms, or only a small region (a spinner, a caret, a
// looping banner) or a few small places (spinners far apart) still moving while the rest has been still for ms and at least a second.
func (v *Verbs) waitStable(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "wait")
	args, ok := service.TypedArguments(c.Args).(*schema.WaitArgs)
	if !ok {
		return r.failed(fail("usage", "invalid wait arguments")), nil
	}
	obs, refused, ok := v.opened(ctx, c, r, "wait")
	if !ok {
		return refused, nil
	}
	if exited, record := obs.AppExited(ctx); exited {
		return r.failed(appGone("the app exited while the session stayed up", record)), nil
	}
	if hold := obs.Scene(ctx); hold != ports.SceneShown {
		return r.failed(inBackground(hold)), nil
	}
	ms, f := r.duration(args.Ms, 1000, "stable for", false, true)
	if f != nil {
		return r.failed(f), nil
	}
	timeout, f := r.duration(args.Timeout, 15, "--timeout", true, true)
	if f != nil {
		return r.failed(f), nil
	}
	var orAfter *float64
	if args.OrAfter != nil {
		limit, failed := r.duration(args.OrAfter, 0, "--or-after", true, true)
		if failed != nil {
			return r.failed(failed), nil
		}
		orAfter = &limit
	}
	if orAfter == nil && ms/1000 > timeout {
		// It could only ever time out, after waiting the whole limit: say so at once.
		return r.failed(fail("usage", fmt.Sprintf("the screen cannot hold still for %g ms within a wait of %g s, so this wait can never succeed; nothing was waited",
			ms, timeout)).WithStep(stillAgain(1000, "--timeout", math.Max(timeout, 2)).Or(stillAgain(ms, "--or-after", timeout)).
			Hint("--or-after waits that long and says what moves"))), nil
	}
	geometry := obs.Geometry()
	regions := observe.Grid{Width: int(geometry.Width), Height: int(geometry.Height), StartRow: observe.StatusRowsOf(geometry.Width, geometry.Height)}
	watch, f := watchedTiles(args, regions)
	if f != nil {
		return r.failed(f), nil
	}
	whole := flag(args.Whole)
	share := observe.LoopShare
	limit := timeout
	if orAfter != nil {
		limit = *orAfter
	}
	w := &stillWait{run: r, obs: obs, quiet: ms / 1000, limit: limit, whole: whole && watch == nil, watch: watch, share: share,
		loops: !whole, early: !whole, regions: regions}
	watched, stop := obs.App().While(ctx)
	defer stop()
	result, err := w.sample(watched)
	if err != nil {
		if end := endedApp(ctx, &watched, obs); end != nil {
			return r.failed(appGone("the app exited while waiting for the screen to settle", end.Record)), nil
		}
		return r.failed(sampleFailure(err)), nil
	}
	if exited, record := obs.AppExited(ctx); exited {
		return r.failed(appGone("the app exited while waiting for the screen to settle", record)), nil
	}
	if err = obs.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	n := float64(r.scale)
	if result.settled || result.regional {
		stableMS := ms
		if result.regional {
			stableMS = 0
			if result.settled {
				stableMS = max(ms, observe.LoopHold*1000) // the hold the wait kept: the loop hold, or the caller's longer ms
			}
		}
		var activity any
		if count, known := obs.Activity(ctx); known {
			activity = count
		}
		out := newObject().set("ok", true).set("still", result.settled).set("stable_ms", int64(math.RoundToEven(stableMS*n))).
			set("changes", result.changes).set("waited_ms", result.appMS).set("activity", activity)
		if r.scale > 1 {
			out.set("stable_app_ms", int64(math.RoundToEven(stableMS))).set("waited_wall_ms", result.wallMS)
		}
		if result.animating != nil {
			move := w.movement(ctx, result)
			move.fill(out)
			if !result.settled {
				move.pauses(out)
			}
			still := len(move.still) != 0
			out.set("still", still)
			if still {
				out.set("note", "check still_region before tapping. --whole waits for every pixel")
			} else {
				out.set("note", "motion covers the watched area")
			}
		}
		return r.finish(out), nil
	}
	move := w.movement(ctx, result)
	if orAfter != nil {
		out := newObject().set("ok", true).set("still", false).set("changes", result.changes).set("waited_ms", result.appMS)
		move.fill(out)
		move.pauses(out)
		if r.scale > 1 {
			out.set("waited_wall_ms", result.wallMS)
		}
		said := "still animating"
		if move.animating == nil {
			said = fmt.Sprintf("not yet still for %g ms", ms)
		}
		if result.rendering {
			said = "render work still pending (" + renderingWhy + ")"
		}
		out.set("note", fmt.Sprintf("%s after %g s of app time: %s", said, *orAfter, move.words(watch != nil)))
		return r.finish(out), nil
	}
	said := move.words(watch != nil)
	step := stillAgain(ms, "--or-after", 5).Hint("it goes on after 5 s and says what moves; or wait for a label of the screen you expect")
	if ignore := move.ignore(regions, watch); len(ignore) != 0 {
		step = step.Or(nextstep.Frostline(append([]string{"wait", "--still", "--ms", number(ms)}, ignore...)...)).Hint("--ignore leaves out what keeps moving")
	}
	if move.animating == nil {
		said = fmt.Sprintf("it had been still for only %d ms when the time ran out (longest pause %d ms)", move.stillForMS, move.longestPauseMS)
		step = stillAgain(ms, "--timeout", math.Ceil(timeout+ms/1000+1))
	}
	if result.rendering {
		said = "render work still pending: " + renderingWhy + ", so the screen it showed was not final"
		step = stillAgain(ms, "--timeout", math.Ceil(2*timeout+ms/1000))
	}
	failure := fail("timeout", fmt.Sprintf("the screen did not settle for %d ms within %.1f s of app time (%d changes): %s", int(ms), timeout,
		result.changes, said)).With("changes", encode(result.changes)).With("why", encode("stability-timeout")).WithStep(step)
	if result.rendering {
		failure = failure.With("render_pending", encode(true))
	}
	moved := newObject()
	move.fill(moved)
	move.pauses(moved)
	copyFields(failure, moved)
	return r.failed(failure), nil
}

// renderingWhy is what the app's Metal record means, for a wait that ran out while it held. The record never extends a wait: a
// guest that keeps it at 1 holds the verdict, not the deadline, and the wait ends at its own limit saying so.
const renderingWhy = "the app's Metal layer has shader compiles or GPU work in flight"

// inBackground refuses a read of an app that `device home` sent to the background or `device lock` locked away: what the
// display shows is not the app's screen, so a look, a wait or a tap judged on it would be wrong.
func inBackground(hold ports.SceneHold) *service.Failure {
	if hold == ports.SceneLocked {
		return lockedFailure("its screen is not up, so nothing of it can be read or waited for")
	}
	return fail("busy", "The app is in the background (device home): its screen is not up, so nothing of it can be read or waited for.").
		With("why", encode("background")).WithStep(foregroundNext)
}

// appGone is the answer of a read that met an exited app. When Frostline itself ended the app the answer says so, as every other one does
// (observe.ReadAppEnd); an abort's reason the supervisor recorded is said with it, as Python's app_gone says it.
func appGone(message string, record []byte) *service.Failure {
	if end := observe.ReadAppEnd(record); end.KilledBy != "" {
		return fail("gone", end.Text(message)).With("why", encode("app-exited")).With("killed_by", encode(end.KilledBy)).WithStep(end.Next)
	}
	abortReason := observe.AbortReason(record)
	if abortReason == "" {
		return fail("gone", message).With("why", encode("app-exited")).WithStep(afterExit)
	}
	return fail("gone", message+": "+observe.AbortedText(abortReason)).With("why", encode("app-exited")).With("abort_reason", encode(abortReason)).
		WithStep(afterExit)
}

func sampleFailure(err error) *service.Failure {
	var read *ports.ReadError
	if errors.As(err, &read) {
		return readFailure(err)
	}
	return fail("evidence-unavailable", "the display did not answer a frame request: "+err.Error()).With("why", encode("evidence-unavailable")).WithStep(observe.SeeScreen().Hint("check the device display").Or(relaunch))
}

// watchedTiles is the tiles --region and --ignore leave to watch; nil means every tile.
func watchedTiles(args *schema.WaitArgs, grid observe.Grid) (map[int]bool, *service.Failure) {
	var watch map[int]bool
	for _, region := range args.Region {
		if len(region) != 4 {
			return nil, fail("usage", "--region takes X,Y,W,H")
		}
		if watch == nil {
			watch = map[int]bool{}
		}
		for tile := range grid.TilesIn(rectOf(region)) {
			watch[tile] = true
		}
	}
	for _, region := range args.Ignore {
		if len(region) != 4 {
			return nil, fail("usage", "--ignore takes X,Y,W,H")
		}
		if watch == nil {
			watch = map[int]bool{}
			for tile := range observe.TileColumns * observe.TileRows {
				watch[tile] = true
			}
		}
		for tile := range grid.TilesIn(rectOf(region)) {
			delete(watch, tile)
		}
	}
	if watch != nil && len(watch) == 0 {
		return nil, fail("usage", fmt.Sprintf("--region / --ignore leave nothing to watch (the grid is %d x %d tiles below the status bar)",
			observe.TileColumns, observe.TileRows)).WithStep(nextstep.Frostline("wait", "--still", "--ms", "500", "--region", "0,100,402,300"))
	}
	return watch, nil
}

func rectOf(v []int64) [4]float64 {
	return [4]float64{float64(v[0]), float64(v[1]), float64(v[2]), float64(v[3])}
}

type stillResult struct {
	animating *[4]int
	// small is the places of a verdict about small motion spread over the screen; changing is the places still moving.
	small          []observe.MotionRegion
	changing       []observe.MotionRegion
	moving         observe.Moving
	changes        int
	appMS          int64
	wallMS         int64
	stillForMS     int64
	longestPauseMS int64
	loopMS         int
	settled        bool
	regional       bool
	rendering      bool // the app's Metal layer was drawing a frame not yet on screen when the time ran out
}

// renderReader is an observer that reads the app's Metal record (the Linux observer; a fake need not).
type renderReader interface {
	RenderPending(ctx context.Context) (pending bool, seq uint64, known bool)
}

// renderHold is what the app's Metal record said during a wait: the app time it last saw first-frame work in flight or begun
// (a new episode), and whether that work was still in flight at the last sample.
type renderHold struct {
	at      float64
	seq     uint64
	seen    bool
	pending bool
}

// note reads the record at app time t. A record the host cannot read changes nothing: the pixels decide, as before.
func (h *renderHold) note(ctx context.Context, rr renderReader, t float64) {
	if rr == nil {
		return
	}
	pending, seq, known := rr.RenderPending(ctx)
	if !known {
		return
	}
	if pending || (h.seen && seq != h.seq) {
		h.at = t
	}
	h.pending, h.seq, h.seen = pending, seq, true
}

// holds says a verdict at t must wait: the app is drawing a frame that is not on screen yet, or began one less than quiet ago.
// A screen still compiling its shaders shows its background, which looks still (RN Skia Hue, Gooey: MEASURED lab 9 12-13).
func (h *renderHold) holds(t, quiet float64) bool {
	return h.pending || h.at >= 0 && t-h.at < quiet
}

type stillWait struct {
	run     *run
	obs     ports.Observer
	watch   map[int]bool
	regions observe.Grid
	quiet   float64
	limit   float64
	share   float64
	whole   bool
	loops   bool
	early   bool
}

// sample watches the screen's tiles until the watch has a verdict or the limit passes.
func (w *stillWait) sample(ctx context.Context) (*stillResult, error) {
	r, n := w.run, float64(w.run.scale)
	period := time.Second / sampleHz
	var watch *observe.StillWatch
	misses := 0
	rr, _ := w.obs.(renderReader)
	render := renderHold{at: -1}
	t0 := r.clock.Now()
	for {
		began := r.clock.Now()
		t := began.Sub(t0).Seconds() / n
		count, known := w.obs.Activity(ctx) // before the capture: a frame presented during it is not missed
		render.note(ctx, rr, t)
		hashes, grid, err := w.obs.Tiles(ctx, w.whole)
		switch {
		case err != nil:
			if ctx.Err() != nil || isReadFailure(err) {
				return nil, err
			}
			misses++
			if misses >= sampleMisses {
				return nil, err
			}
			if watch != nil && w.whole {
				watch = nil // a gap cannot count toward a continuous hold
			}
		default:
			misses = 0
			if watch == nil {
				watch = observe.NewStillWatch(grid, w.quiet, w.loops, w.watch, w.share, w.early)
			}
			if verdict := watch.FeedHashes(t, hashes); verdict != nil && !render.holds(t, w.quiet) {
				return w.verdict(watch, verdict, t, n), nil
			}
			if t >= w.limit {
				result := w.unsettled(watch, grid, t, n)
				result.rendering = render.holds(t, w.quiet)
				return result, nil
			}
		}
		if watch == nil && t >= w.limit {
			return nil, errors.New("the display answered no frame")
		}
		wait := min(period-r.clock.Now().Sub(began), time.Duration((w.limit-t)*n*float64(time.Second)))
		if known {
			_ = w.obs.AwaitPresent(ctx, count, max(wait, time.Millisecond))
		} else {
			_ = r.clock.Wait(ctx, max(wait, 0))
		}
		if ctx.Err() != nil {
			return nil, fmt.Errorf("wait for the screen: %w", ctx.Err())
		}
	}
}

func (w *stillWait) unsettled(watch *observe.StillWatch, grid observe.Grid, t, n float64) *stillResult {
	moving := watch.Moving()
	result := &stillResult{changes: watch.Changes, appMS: roundMS(t), wallMS: roundMS(t * n), moving: moving, loopMS: watch.LoopMS(),
		changing: watch.Regions(), stillForMS: roundMS(watch.StillFor()), longestPauseMS: roundMS(watch.LongestPause())}
	if w.whole && len(moving.Tiles) != 0 {
		rect := grid.Rect(moving.Tiles)
		result.animating = &rect
	}
	return result
}

func roundMS(seconds float64) int64 { return int64(math.RoundToEven(seconds * 1000)) }

func isReadFailure(err error) bool {
	var read *ports.ReadError
	return errors.As(err, &read) && read != nil && read.Kind != ports.ReadFailed && read.Kind != ports.ReadTimedOut
}

func (w *stillWait) verdict(watch *observe.StillWatch, v *observe.StillVerdict, t, n float64) *stillResult {
	out := &stillResult{settled: v.Still, changes: watch.Changes, appMS: roundMS(t), wallMS: roundMS(t * n), animating: v.Animating, regional: v.Regional}
	if v.Animating != nil {
		out.small, out.changing = v.Small, v.Small
		if out.changing == nil {
			out.changing = watch.Regions()
		}
		out.stillForMS, out.longestPauseMS = roundMS(watch.StillFor()), roundMS(watch.LongestPause())
		out.moving = watch.Moving()
		if v.Moving != nil {
			out.moving = *v.Moving
		}
		out.loopMS = v.LoopMS
		if out.loopMS == 0 {
			out.loopMS = watch.LoopMS()
		}
	}
	return out
}

// movement is what kept a screen from settling: the moving rectangle, its share of the watched screen, the rectangles that are
// still, the visible labels inside it, and each place that kept changing on its own (so a caller can tell a spinner from a map from
// a video, and wait for or leave out exactly that).
type movement struct {
	animating      *[4]int
	covers         *bool
	still          [][4]int
	labels         []string
	changing       []changing
	pct            float64
	stillForMS     int64
	longestPauseMS int64
	loopMS         int
	places         int // how many places kept changing, the ones not listed too
}

// changing is one place that kept changing, as the answer lists it.
//
//nolint:govet // the answer lists the kind and the place first
type changing struct {
	Kind    string   `json:"kind"`
	Rect    [4]int   `json:"rect"`
	Changes int      `json:"changes"`
	Labels  []string `json:"labels"`
}

const (
	movingLabelLimit = 8
	placeLabelLimit  = 3
	// listedPlaces is how many places an answer lists, the largest first; the still area leaves out all of them.
	listedPlaces = 6
)

func (w *stillWait) movement(ctx context.Context, res *stillResult) *movement {
	m := &movement{pct: res.moving.Pct, still: [][4]int{}, loopMS: res.loopMS, stillForMS: res.stillForMS,
		longestPauseMS: res.longestPauseMS}
	for _, region := range res.changing[:min(len(res.changing), listedPlaces)] {
		m.changing = append(m.changing, changing{Kind: region.Kind, Rect: region.Rect, Changes: region.Changes, Labels: []string{}})
	}
	m.places = len(res.changing)
	if len(res.moving.Tiles) == 0 {
		return m
	}
	rect := w.regions.Rect(res.moving.Tiles)
	if res.animating != nil {
		rect = *res.animating
	}
	m.animating = &rect
	// moved is where the motion is: the rectangle around it, or, for small motion in several places, those places alone.
	moved := [][4]int{rect}
	switch {
	case res.small != nil:
		m.still = w.regions.StillOutside(res.small, w.watch)
		moved = moved[:0]
		for _, region := range res.small {
			moved = append(moved, region.Rect)
		}
	case res.settled || res.regional:
		m.still = w.regions.StillRects(rect, w.watch)
	}
	if body := w.obs.LastAction(ctx); body != nil {
		if evidence, ok := observe.ParseActionEvidence(body); ok && len(evidence.Target) == 2 {
			covered := slices.ContainsFunc(moved, func(r [4]int) bool { return inRect(evidence.Target, r) })
			m.covers = &covered
		}
	}
	m.labels = []string{}
	if screen, err := w.obs.Read(ctx, false); err == nil {
		width, height := float64(w.regions.Width), float64(w.regions.Height)
		for i := range screen.Nodes {
			n := &screen.Nodes[i]
			name := observe.NodeName(n)
			if n.Visible == nil || !*n.Visible || name == "" {
				continue
			}
			if len(n.Frame) == 4 && n.Frame[2]*n.Frame[3] > 0.5*width*height {
				continue // a container the size of the screen names nothing
			}
			if !slices.Contains(m.labels, name) && slices.ContainsFunc(moved, func(r [4]int) bool { return inRect(n.Center, r) }) {
				m.labels = append(m.labels, name)
			}
			for j := range m.changing {
				if p := &m.changing[j]; len(p.Labels) < placeLabelLimit && inRect(n.Center, p.Rect) && !slices.Contains(p.Labels, name) {
					p.Labels = append(p.Labels, name)
				}
			}
		}
		m.labels = m.labels[:min(len(m.labels), movingLabelLimit)]
	}
	return m
}

// ignore is the --ignore options that leave out what keeps moving, when that leaves half of the watched screen or more to watch;
// "" when it would not.
func (m *movement) ignore(grid observe.Grid, watch map[int]bool) []string {
	if m.places == 0 || m.places > placeLabelLimit {
		return nil
	}
	out := map[int]bool{}
	words := make([]string, 0, 2*len(m.changing))
	for i := range m.changing {
		for tile := range grid.TilesIn(rectOf64(m.changing[i].Rect)) {
			if watch == nil || watch[tile] {
				out[tile] = true
			}
		}
		words = append(words, "--ignore", box(m.changing[i].Rect))
	}
	watched := observe.TileColumns * observe.TileRows
	if watch != nil {
		watched = len(watch)
	}
	if 2*len(out) > watched {
		return nil
	}
	return words
}

func rectOf64(r [4]int) [4]float64 {
	return [4]float64{float64(r[0]), float64(r[1]), float64(r[2]), float64(r[3])}
}

func box(r [4]int) string { return fmt.Sprintf("%d,%d,%d,%d", r[0], r[1], r[2], r[3]) }

func inRect(p []float64, rect [4]int) bool {
	return len(p) == 2 && float64(rect[0]) <= p[0] && p[0] < float64(rect[0]+rect[2]) && float64(rect[1]) <= p[1] && p[1] < float64(rect[1]+rect[3])
}

// fill adds the movement's fields to an answer, in the order the Python CLI wrote them, then the places that kept changing.
func (m *movement) fill(out *object) {
	out.set("moving_pct", py(m.pct)).set("still_region", m.still)
	if m.animating != nil {
		out.set("animating", m.animating).set("covers_last_target", m.covers).set("moving_labels", m.labels)
	}
	if m.loopMS != 0 {
		out.set("loop_ms", m.loopMS)
	}
	if len(m.changing) != 0 {
		out.set("changing", m.changing)
	}
}

// pauses adds how long the watched screen had been unchanged at the end, and its longest pause, to an answer about a screen that did
// not settle.
func (m *movement) pauses(out *object) {
	out.set("still_for_ms", m.stillForMS).set("longest_pause_ms", m.longestPauseMS)
}

// words is the movement in a sentence.
func (m *movement) words(part bool) string {
	if m.animating == nil {
		return fmt.Sprintf("nothing had moved in the last second (still for %d ms, longest pause %d ms)", m.stillForMS, m.longestPauseMS)
	}
	area := "the screen"
	if part {
		area = "the watched area"
	}
	text := fmt.Sprintf("%g %% of %s keeps moving, inside %s", m.pct, area, box(*m.animating))
	if len(m.labels) != 0 {
		shown := make([]string, 0, 4)
		for _, label := range m.labels[:min(len(m.labels), 4)] {
			shown = append(shown, `"`+label+`"`)
		}
		text += " (" + strings.Join(shown, ", ") + ")"
	}
	if m.loopMS != 0 {
		text += fmt.Sprintf(", the same frames every %d ms (a loop)", m.loopMS)
	}
	if len(m.changing) != 0 {
		places := make([]string, 0, placeLabelLimit)
		for _, p := range m.changing[:min(len(m.changing), placeLabelLimit)] {
			places = append(places, p.Kind+" "+box(p.Rect))
		}
		if more := m.places - len(places); more > 0 {
			places = append(places, fmt.Sprintf("%d more", more))
		}
		text += "; changing: " + strings.Join(places, "; ")
	}
	if m.longestPauseMS != 0 {
		text += fmt.Sprintf("; longest pause %d ms", m.longestPauseMS)
	}
	return text
}
