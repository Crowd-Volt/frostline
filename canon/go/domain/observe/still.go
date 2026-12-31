package observe

import (
	"encoding/binary"
	"math"
	"slices"
	"strings"
)

// The screen watch of wait-stable (frostline_core.ScreenWatch): the screen as a grid of tile hashes, sampled over app time. It says
// when the screen has changed and is still again, or when only a small region keeps moving (a spinner, a caret, a looping banner)
// while the rest has been still. The bookkeeping is pure; the caller feeds it one sample per captured frame.

// The grid and the loop rule, as the Python CLI states them.
const (
	TileColumns = 6
	TileRows    = 12
	// StatusRows are the rows of the status bar, which a content watch leaves out (StatusRowsOf: on every screen but one).
	StatusRows = 100
	// LoopShare is the largest share of the tiles a looping region may cover (LOOP_SHARE).
	LoopShare = 0.12
	// LoopHold is how long a loop must have been the only thing moving, in app seconds. A tap that waits for the screen holds longer
	// (LOOP_HOLD_S): it has to tell its own effect from a loop.
	LoopHold = 1.0
	// regionalShare: an unproven loop must stay in one rectangle no larger than half the content.
	regionalShare = 0.5
	// An animation that does not end: tiles that change in each second of ambientHold app seconds with no pause of
	// ambientGap, at most ambientShare of the watched ones. The rest must be still for the caller's hold as always.
	ambientHold  = 3.0
	ambientGap   = 0.5
	ambientShare = 2.0 / 3
	// settleQuiet is the quiet an early-region verdict needs (SETTLE_QUIET_S).
	settleQuiet = 0.25
	maxSeen     = 4096
	maxGaps     = 64
)

// StatusRowsOf is how many rows at the top of a glass of width x height points a content watch leaves out: StatusRows, and none on the
// outer screen of a phone that folds. Its clock stands in a column at the side, beside the app's own first rows: left out, a tap that
// changes the title of a page alone changed nothing. The clock's minute counts as a change there, once a minute.
func StatusRowsOf(width, height int64) int {
	if width == 466 && height == 678 {
		return 0
	}
	return StatusRows
}

// Grid is the tiles of one display: its size and the first row the tiles cover.
type Grid struct {
	Width, Height, StartRow int
}

func (g Grid) cell() (tileWidth, tileHeight int) {
	return g.Width / TileColumns, (g.Height - g.StartRow) / TileRows
}

// TilesIn is the indexes of the tiles a rectangle [x y w h] touches.
func (g Grid) TilesIn(rect [4]float64) map[int]bool {
	tw, th := g.cell()
	out := map[int]bool{}
	for ty := range TileRows {
		y0 := g.StartRow + ty*th
		y1 := y0 + th
		if ty == TileRows-1 {
			y1 = g.Height
		}
		for tx := range TileColumns {
			x0 := tx * tw
			x1 := x0 + tw
			if tx == TileColumns-1 {
				x1 = g.Width
			}
			if rect[0] < float64(x1) && rect[0]+rect[2] > float64(x0) && rect[1] < float64(y1) && rect[1]+rect[3] > float64(y0) {
				out[ty*TileColumns+tx] = true
			}
		}
	}
	return out
}

// Rect is the bounding rectangle [x y w h] of a set of tiles.
func (g Grid) Rect(tiles []int) [4]int {
	tw, th := g.cell()
	minX, minY, maxX, maxY := TileColumns, TileRows, -1, -1
	for _, i := range tiles {
		minX, maxX = min(minX, i%TileColumns), max(maxX, i%TileColumns)
		minY, maxY = min(minY, i/TileColumns), max(maxY, i/TileColumns)
	}
	x0, y0 := minX*tw, g.StartRow+minY*th
	x1, y1 := (maxX+1)*tw, g.StartRow+(maxY+1)*th
	if maxX == TileColumns-1 {
		x1 = g.Width
	}
	if maxY == TileRows-1 {
		y1 = g.Height
	}
	return [4]int{x0, y0, x1 - x0, y1 - y0}
}

// StillRects are the tile-aligned rectangles of the watched area outside the movement bounds. watch is nil for every tile.
func (g Grid) StillRects(moving [4]int, watch map[int]bool) [][4]int {
	return g.stillOutside(g.TilesIn([4]float64{float64(moving[0]), float64(moving[1]), float64(moving[2]), float64(moving[3])}), watch)
}

// StillOutside is StillRects for motion in several places: the watched tiles none of the regions touches.
func (g Grid) StillOutside(regions []MotionRegion, watch map[int]bool) [][4]int {
	inside := map[int]bool{}
	for i := range regions {
		r := regions[i].Rect
		for tile := range g.TilesIn([4]float64{float64(r[0]), float64(r[1]), float64(r[2]), float64(r[3])}) {
			inside[tile] = true
		}
	}
	return g.stillOutside(inside, watch)
}

func (g Grid) stillOutside(inside, watch map[int]bool) [][4]int {
	still := map[int]bool{}
	for i := range TileColumns * TileRows {
		if (watch == nil || watch[i]) && !inside[i] {
			still[i] = true
		}
	}
	type run struct{ left, right int }
	type groupKey struct {
		first int
		run   run
	}
	last := map[groupKey]int{}
	var order []groupKey
	previous := map[run]int{}
	for row := range TileRows {
		runs := make([]run, 0, TileColumns)
		for col := range TileColumns {
			if !still[row*TileColumns+col] {
				continue
			}
			if n := len(runs); n != 0 && runs[n-1].right == col-1 {
				runs[n-1].right = col
			} else {
				runs = append(runs, run{col, col})
			}
		}
		current := map[run]int{}
		for _, r := range runs {
			first, seen := previous[r]
			if !seen {
				first = row
			}
			current[r] = first
			key := groupKey{first, r}
			if _, known := last[key]; !known {
				order = append(order, key)
			}
			last[key] = row
		}
		previous = current
	}
	out := make([][4]int, 0, len(order))
	for _, key := range order {
		out = append(out, g.Rect([]int{key.first*TileColumns + key.run.left, last[key]*TileColumns + key.run.right}))
	}
	return out
}

// Moving is what moved in the last second: the tiles and their share of the watched screen.
type Moving struct {
	Tiles []int
	Pct   float64
}

// StillVerdict is a watch's answer once the screen is still or only a region loops.
type StillVerdict struct {
	// Animating is the rectangle that keeps moving, nil for a still screen.
	Animating *[4]int
	// Moving and LoopMS describe the motion of a region verdict.
	Moving *Moving
	// Small is the places of small repeating motion spread over the screen, for a verdict that found the rest still around them.
	Small  []MotionRegion
	LoopMS int
	// Still is true when the watched area (outside the moving region) is still.
	Still bool
	// Regional says the verdict is an early one about a region that has moved the whole time.
	Regional bool
}

// StillWatch is the bookkeeping of one wait-stable.
type StillWatch struct {
	changedAt    map[int]float64
	seen         map[string]float64
	loopSet      map[int]bool
	watch        map[int]bool
	key          string
	last         []uint32
	base         []uint32
	motionTimes  []float64
	moves        []move
	gaps         []float64
	cells        cellWatch
	grid         Grid
	share        float64
	quiet        float64
	t0           float64
	t            float64
	changedLast  float64
	longestPause float64
	Changes      int
	loops        bool
	earlyRegions bool
	Changed      bool
	started      bool
}

// move is one sample that changed: when, and which watched tiles.
type move struct {
	tiles []int
	at    float64
}

// NewStillWatch starts a watch. quiet is the app seconds the screen must be still; watch is the tiles that count (nil: all);
// loops lets a small region keep moving; earlyRegions lets an unproven region settle early.
func NewStillWatch(grid Grid, quiet float64, loops bool, watch map[int]bool, share float64, earlyRegions bool) *StillWatch {
	return &StillWatch{grid: grid, quiet: quiet, loops: loops, watch: watch, share: share, earlyRegions: earlyRegions,
		changedAt: map[int]float64{}, seen: map[string]float64{}}
}

// Moving is what moved in the last second of app time.
func (w *StillWatch) Moving() Moving {
	var tiles []int
	for i, at := range w.changedAt {
		if w.t-at < 1.0 {
			tiles = append(tiles, i)
		}
	}
	slices.Sort(tiles)
	total := len(w.last)
	if w.watch != nil {
		total = len(w.watch)
	}
	pct := 0.0
	if total != 0 {
		pct = roundTo(100*float64(len(tiles))/float64(total), 1)
	}
	return Moving{Tiles: tiles, Pct: pct}
}

func roundTo(v float64, places int) float64 {
	scale := math.Pow(10, float64(places))
	return math.RoundToEven(v*scale) / scale
}

// LoopMS is the period, in app milliseconds, when the same frames keep coming back; 0 when they do not.
func (w *StillWatch) LoopMS() int {
	g := slices.Sorted(slices.Values(w.gaps))
	if len(g) < 4 || g[3*len(g)/4] > 1.3*g[len(g)/4]+0.06 {
		return 0
	}
	return int(math.RoundToEven(g[len(g)/2] * 1000))
}

func (w *StillWatch) regional(t float64) *StillVerdict {
	if !w.loops || !w.earlyRegions || t-w.t0 < LoopHold || len(w.motionTimes) == 0 {
		return nil
	}
	if t-w.motionTimes[len(w.motionTimes)-1] >= settleQuiet {
		return nil
	}
	loopMS := w.LoopMS()
	if len(w.motionTimes) < 3 && loopMS == 0 {
		return nil
	}
	motion := w.Moving()
	if len(motion.Tiles) == 0 {
		return nil
	}
	rect := w.grid.Rect(motion.Tiles)
	covered := 0
	inside := w.grid.TilesIn([4]float64{float64(rect[0]), float64(rect[1]), float64(rect[2]), float64(rect[3])})
	area := len(w.last)
	if w.watch != nil {
		area = len(w.watch)
	}
	for i := range w.last {
		if inside[i] && (w.watch == nil || w.watch[i]) {
			covered++
		}
	}
	// An explicit hold longer than the loop hold is the caller's: the screen outside the moving region must have been still that long
	// (d.wait({still: true, ms: 2500}) came back after about a second, with a spinner on screen).
	if w.quiet > LoopHold {
		outside := w.t0
		for i, at := range w.changedAt {
			if !inside[i] && (w.watch == nil || w.watch[i]) {
				outside = max(outside, at)
			}
		}
		if t-outside < w.quiet {
			return nil
		}
	}
	if float64(covered) <= regionalShare*float64(area) || loopMS != 0 {
		return &StillVerdict{Still: area > covered, Animating: &rect, Regional: true, Moving: &motion, LoopMS: loopMS}
	}
	return nil
}

// watchedCells is how many cells lie in the watched tiles.
func (w *StillWatch) watchedCells() int {
	n := 0
	for i := range CellColumns * CellRows {
		if w.watchesCell(i) {
			n++
		}
	}
	return n
}

func (w *StillWatch) watchesCell(cell int) bool {
	return w.watch == nil || w.watch[w.grid.tileOfCell(cell)]
}

// Regions names the places that were changing at the end of the wait: those that changed in the last second, or, when nothing did,
// those that changed last. It is empty when nothing changed, or when the samples carried no cells.
func (w *StillWatch) Regions() []MotionRegion {
	cells := w.cells.changedSince(w.t - 1.0)
	if len(cells) == 0 && w.Changes != 0 {
		cells = w.cells.changedSince(w.latest() - settleQuiet)
	}
	return w.grid.regions(cells, func(i int) int { return w.cells.cells[i].total }, w.watchedCells())
}

// StillFor is how long, in app seconds, the watched area had not changed at the last sample.
func (w *StillWatch) StillFor() float64 { return w.t - w.latest() }

// LongestPause is the longest time, in app seconds, in which nothing in the watched area changed.
func (w *StillWatch) LongestPause() float64 { return max(w.longestPause, w.StillFor()) }

// small is the verdict for a screen that is still but for small motion repeating in places: several spinners far apart are too many
// tiles for the loop rule and too wide a box for an early region, and cover a few percent of the screen.
func (w *StillWatch) small(t float64) *StillVerdict {
	if !w.loops || !w.earlyRegions {
		return nil
	}
	hold := max(w.quiet, LoopHold)
	if t-w.t0 < hold {
		return nil
	}
	watched := w.watchedCells()
	active, ok := w.cells.repeating(t, hold, watched)
	if !ok {
		return nil
	}
	// Every tile that changed in the hold must be one the cells account for: a change the cells do not see ends this.
	covered := map[int]bool{}
	for _, i := range active {
		x0, y0, x1, y1 := w.grid.cellRect(i)
		for tile := range w.grid.TilesIn([4]float64{float64(x0), float64(y0), float64(x1 - x0), float64(y1 - y0)}) {
			covered[tile] = true
		}
	}
	var tiles []int
	for i, at := range w.changedAt {
		if t-at < hold {
			if !covered[i] {
				return nil
			}
			tiles = append(tiles, i)
		}
	}
	if len(tiles) == 0 {
		return nil
	}
	slices.Sort(tiles)
	regions := w.grid.regions(active, func(i int) int { return w.cells.cells[i].total }, watched)
	if len(w.grid.StillOutside(regions, w.watch)) == 0 {
		return nil
	}
	rect := w.grid.Rect(tiles)
	total := len(w.last)
	if w.watch != nil {
		total = len(w.watch)
	}
	motion := Moving{Tiles: tiles, Pct: roundTo(100*float64(len(tiles))/float64(total), 1)}
	return &StillVerdict{Still: true, Animating: &rect, Moving: &motion, Small: regions}
}

// Feed takes one sample of tile hashes at app time t. It returns nil while the watch goes on, and the verdict once the screen is
// still or only a loop moves.
func (w *StillWatch) Feed(t float64, tiles []uint32) *StillVerdict {
	return w.FeedHashes(t, Hashes{Tiles: tiles})
}

// FeedHashes is Feed with the frame's cells too.
func (w *StillWatch) FeedHashes(t float64, frame Hashes) *StillVerdict {
	tiles := frame.Tiles
	if tiles == nil {
		return nil
	}
	if !w.started {
		w.started, w.t0, w.changedLast = true, t, t
	}
	if w.last == nil {
		w.last, w.base = tiles, tiles
	}
	w.t = t
	var moved []int
	for i := range min(len(w.last), len(tiles)) {
		if w.last[i] != tiles[i] && (w.watch == nil || w.watch[i]) {
			moved = append(moved, i)
		}
	}
	w.trackFrames(t, tiles)
	w.cells.feed(t, frame.Cells, w.watchesCell)
	if w.earlyRegions {
		for len(w.motionTimes) != 0 && t-w.motionTimes[0] >= LoopHold {
			w.motionTimes = w.motionTimes[1:]
		}
		if len(moved) != 0 {
			w.motionTimes = append(w.motionTimes, t)
		}
	}
	if len(moved) != 0 {
		w.moves = append(w.moves, move{at: t, tiles: moved})
		w.Changes++
		for _, i := range moved {
			w.changedAt[i] = t
		}
		w.longestPause, w.changedLast = max(w.longestPause, t-w.changedLast), t
	}
	w.last = tiles
	if !w.Changed && (len(moved) != 0 && w.watch != nil || w.watch == nil && !slices.Equal(tiles, w.base)) {
		w.Changed = true
	}
	active := map[int]bool{}
	for i, at := range w.changedAt {
		if t-at < w.quiet {
			active[i] = true
		}
	}
	if len(active) == 0 {
		if t-w.latest() >= w.quiet {
			return &StillVerdict{Still: true}
		}
		return nil
	}
	if regional := w.regional(t); regional != nil {
		return regional
	}
	if !w.loops || float64(len(active)) > w.share*float64(len(tiles)) {
		w.loopSet = nil
		return w.spread(t)
	}
	region := map[int]bool{}
	for i := range w.loopSet {
		region[i] = true
	}
	for i := range active {
		region[i] = true
	}
	if float64(len(region)) > w.share*float64(len(tiles)) {
		region = active
	}
	w.loopSet = region
	hold := max(w.quiet, LoopHold)
	outside := w.t0
	for i, at := range w.changedAt {
		if !region[i] {
			outside = max(outside, at)
		}
	}
	if t-outside >= hold {
		rect := w.grid.Rect(slices.Collect(mapKeys(region)))
		return &StillVerdict{Still: true, Animating: &rect}
	}
	return w.spread(t)
}

// spread is the verdict for motion no loop region holds: small places far apart, else an animation that does not end.
func (w *StillWatch) spread(t float64) *StillVerdict {
	if verdict := w.small(t); verdict != nil {
		return verdict
	}
	return w.ambient(t)
}

// ambient is the verdict for decoration too large for a region and too slow to repeat exactly (a turning gradient logo over a
// third of an onboarding screen). The tiles that changed in every second of the ambient hold, without a pause, are that
// animation; everything else must have been still for the caller's hold, as for any still screen. Something crossing the
// screen, pieces still appearing and a running scroll all change tiles that are not part of it.
func (w *StillWatch) ambient(t float64) *StillVerdict {
	hold := max(w.quiet, ambientHold)
	for len(w.moves) != 0 && t-w.moves[0].at > hold {
		w.moves = w.moves[1:]
	}
	if !w.loops || !w.earlyRegions || t-w.t0 < hold {
		return nil
	}
	start := t - hold
	seconds := min(int(math.Ceil(hold)), 62)
	seen := map[int]int{} // the tile's seconds of the hold that saw it change, one bit each
	for i := range w.moves {
		second := min(max(int((w.moves[i].at-start)*float64(seconds)/hold), 0), seconds-1)
		for _, tile := range w.moves[i].tiles {
			seen[tile] |= 1 << second
		}
	}
	animation := map[int]bool{}
	for tile, bits := range seen {
		if bits == 1<<seconds-1 {
			animation[tile] = true
		}
	}
	watched := len(w.last)
	if w.watch != nil {
		watched = len(w.watch)
	}
	if len(animation) == 0 || float64(len(animation)) > ambientShare*float64(watched) {
		return nil
	}
	last := start
	for i := range w.moves {
		part := 0
		for _, tile := range w.moves[i].tiles {
			if animation[tile] {
				part++
			}
		}
		if part != len(w.moves[i].tiles) && t-w.moves[i].at < w.quiet {
			return nil // something else changed within the hold the caller asked for
		}
		if part != 0 {
			if w.moves[i].at-last > ambientGap {
				return nil
			}
			last = w.moves[i].at
		}
	}
	if t-last > ambientGap {
		return nil
	}
	tiles := slices.Sorted(mapKeys(animation))
	rect := w.grid.Rect(tiles)
	motion := Moving{Tiles: tiles, Pct: roundTo(100*float64(len(tiles))/float64(watched), 1)}
	return &StillVerdict{Still: true, Regional: true, Animating: &rect, Moving: &motion}
}

func mapKeys(m map[int]bool) func(yield func(int) bool) {
	return func(yield func(int) bool) {
		for k := range m {
			if !yield(k) {
				return
			}
		}
	}
}

func (w *StillWatch) latest() float64 {
	at := w.t0
	for _, v := range w.changedAt {
		at = max(at, v)
	}
	return at
}

// trackFrames notes a frame seen before after other frames: one turn of a loop.
func (w *StillWatch) trackFrames(t float64, tiles []uint32) {
	var key strings.Builder
	var word [4]byte
	for i, hash := range tiles {
		if w.watch != nil && !w.watch[i] {
			continue
		}
		binary.LittleEndian.PutUint32(word[:], hash)
		key.Write(word[:])
	}
	k := key.String()
	if k == w.key && w.key != "" {
		return
	}
	if at, again := w.seen[k]; again {
		w.gaps = append(w.gaps, t-at)
		if len(w.gaps) > maxGaps {
			w.gaps = w.gaps[len(w.gaps)-maxGaps:]
		}
	}
	if _, known := w.seen[k]; len(w.seen) < maxSeen || known {
		w.seen[k] = t
	}
	w.key = k
}
