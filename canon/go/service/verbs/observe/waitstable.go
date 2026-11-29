package observeverbs

import (
	"context"
	"errors"
	"fmt"
	"math"
	"strings"
	"time"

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
// looping banner) still moving while the rest has been still for ms and at least a second.
func (v *Verbs) waitStable(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "wait-stable")
	args, ok := service.TypedArguments(c.Args).(*schema.WaitStableArgs)
	if !ok {
		return r.failed(fail("usage", "invalid wait-stable arguments")), nil
	}
	obs, refused, ok := v.opened(ctx, c, r, "wait-stable")
	if !ok {
		return refused, nil
	}
	if obs.AppExited(ctx) {
		return r.failed(appGone("the app exited while the session stayed up")), nil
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
	geometry := obs.Geometry()
	regions := observe.Grid{Width: int(geometry.Width), Height: int(geometry.Height), StartRow: observe.StatusRows}
	watch, f := watchedTiles(args, regions)
	if f != nil {
		return r.failed(f), nil
	}
	whole := flag(args.Whole)
	share := observe.LoopShare
	if args.AllowMoving != nil {
		share = math.Max(0, math.Min(100, *args.AllowMoving)) / 100
	}
	limit := timeout
	if orAfter != nil {
		limit = *orAfter
	}
	w := &stillWait{run: r, obs: obs, quiet: ms / 1000, limit: limit, whole: whole && watch == nil, watch: watch, share: share,
		loops: !whole, early: !whole && args.AllowMoving == nil, regions: regions}
	result, err := w.sample(ctx)
	if err != nil {
		return r.failed(sampleFailure(err)), nil
	}
	if obs.AppExited(ctx) {
		return r.failed(appGone("the app exited while waiting for the screen to settle")), nil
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
			still := len(move.still) != 0
			out.set("still", still)
			if still {
				out.set("note", "check still_region before tapping. --whole waits for every pixel")
			} else {
				out.set("note", "motion covers the watched area")
			}
		}
		return r.finish(out, nil), nil
	}
	move := w.movement(ctx, result)
	if orAfter != nil {
		out := newObject().set("ok", true).set("still", false).set("changes", result.changes).set("waited_ms", result.appMS)
		move.fill(out)
		if r.scale > 1 {
			out.set("waited_wall_ms", result.wallMS)
		}
		out.set("note", fmt.Sprintf("still animating after %g s of app time: %s", *orAfter, move.words(watch != nil)))
		return r.finish(out, nil), nil
	}
	next := fmt.Sprintf("frostline wait-stable %d --or-after 5   (go on after 5 s and learn what moves)", int(ms))
	if move.animating != nil && move.pct <= 50 {
		next += fmt.Sprintf(", or --ignore %d,%d,%d,%d", move.animating[0], move.animating[1], move.animating[2], move.animating[3])
	}
	failure := fail("timeout", fmt.Sprintf("the screen did not settle for %d ms within %.1f s of app time (%d changes): %s", int(ms), timeout,
		result.changes, move.words(watch != nil))).with("changes", result.changes).with("why", "stability-timeout").
		with("next", next+", or frostline wait-for LABEL --timeout 20")
	moved := newObject()
	move.fill(moved)
	copyFields(failure, moved)
	return r.failed(failure), nil
}

func appGone(message string) *failure {
	return fail("gone", message).with("why", "app-exited").with("next", "frostline doctor --last   (why it exited; frostline logs --native --tail 40 shows its last lines), then frostline relaunch")
}

func sampleFailure(err error) *failure {
	var read *ports.ReadError
	if errors.As(err, &read) {
		return readFailure(err)
	}
	return fail("evidence-unavailable", "the display did not answer a frame request: "+err.Error()).with("why", "evidence-unavailable").
		with("next", "frostline screenshot PATH to check the device display, then frostline relaunch")
}

// watchedTiles is the tiles --region and --ignore leave to watch; nil means every tile.
func watchedTiles(args *schema.WaitStableArgs, grid observe.Grid) (map[int]bool, *failure) {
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
			observe.TileColumns, observe.TileRows)).with("next", "frostline wait-stable 500 --region 0,100,402,300")
	}
	return watch, nil
}

func rectOf(v []int64) [4]float64 {
	return [4]float64{float64(v[0]), float64(v[1]), float64(v[2]), float64(v[3])}
}

type stillResult struct {
	animating *[4]int
	moving    observe.Moving
	changes   int
	appMS     int64
	wallMS    int64
	loopMS    int
	settled   bool
	regional  bool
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
	t0 := r.clock.Now()
	for {
		began := r.clock.Now()
		t := began.Sub(t0).Seconds() / n
		count, known := w.obs.Activity(ctx) // before the capture: a frame presented during it is not missed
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
			if verdict := watch.Feed(t, hashes); verdict != nil {
				return w.verdict(watch, verdict, t, n), nil
			}
			if t >= w.limit {
				return w.unsettled(watch, grid, t, n), nil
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
	result := &stillResult{changes: watch.Changes, appMS: roundMS(t), wallMS: roundMS(t * n), moving: moving, loopMS: watch.LoopMS()}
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
// still, and the visible labels inside it (so a caller can tell a spinner from a map from a video).
type movement struct {
	animating *[4]int
	covers    *bool
	still     [][4]int
	labels    []string
	pct       float64
	loopMS    int
}

func (w *stillWait) movement(ctx context.Context, res *stillResult) *movement {
	m := &movement{pct: res.moving.Pct, still: [][4]int{}, loopMS: res.loopMS}
	if len(res.moving.Tiles) == 0 {
		return m
	}
	rect := w.regions.Rect(res.moving.Tiles)
	if res.animating != nil {
		rect = *res.animating
	}
	m.animating = &rect
	if res.settled || res.regional {
		m.still = w.regions.StillRects(rect, w.watch)
	}
	if body, err := w.obs.RunFile(lastActionRecord); err == nil {
		if evidence, ok := observe.ParseActionEvidence(body); ok && len(evidence.Target) == 2 {
			covered := inRect(evidence.Target, rect)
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
			if len(n.Frame) == 4 && n.Frame[2]*n.Frame[3] > 0.5*width*height || containsString(m.labels, name) {
				continue // a container the size of the screen names nothing; a label once
			}
			if inRect(n.Center, rect) {
				m.labels = append(m.labels, name)
			}
		}
		m.labels = m.labels[:min(len(m.labels), 8)]
	}
	return m
}

func containsString(list []string, s string) bool {
	for _, item := range list {
		if item == s {
			return true
		}
	}
	return false
}

func inRect(p []float64, rect [4]int) bool {
	return len(p) == 2 && float64(rect[0]) <= p[0] && p[0] < float64(rect[0]+rect[2]) && float64(rect[1]) <= p[1] && p[1] < float64(rect[1]+rect[3])
}

// fill adds the movement's fields to an answer, in the order the Python CLI wrote them.
func (m *movement) fill(out *object) {
	out.set("moving_pct", py(m.pct)).set("still_region", m.still)
	if m.animating != nil {
		out.set("animating", m.animating).set("covers_last_target", m.covers).set("moving_labels", m.labels)
	}
	if m.loopMS != 0 {
		out.set("loop_ms", m.loopMS)
	}
}

// words is the movement in a sentence.
func (m *movement) words(part bool) string {
	if m.animating == nil {
		return "it changed, then nothing moved in the last second"
	}
	area := "the screen"
	if part {
		area = "the watched area"
	}
	box := fmt.Sprintf("%d,%d,%d,%d", m.animating[0], m.animating[1], m.animating[2], m.animating[3])
	text := fmt.Sprintf("%g %% of %s keeps moving, inside %s", m.pct, area, box)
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
	return text
}
