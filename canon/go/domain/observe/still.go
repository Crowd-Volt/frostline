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
	// StatusRows are the rows of the status bar, which a content watch leaves out.
	StatusRows = 100
	// LoopShare is the largest share of the tiles a looping region may cover (LOOP_SHARE).
	LoopShare = 0.12
	// LoopHold is how long a loop must have been the only thing moving (LOOP_HOLD_S), in app seconds.
	LoopHold = 1.0
	// regionalShare: an unproven loop must stay in one rectangle no larger than half the content.
	regionalShare = 0.5
	// settleQuiet is the quiet an early-region verdict needs (SETTLE_QUIET_S).
	settleQuiet = 0.25
	maxSeen     = 4096
	maxGaps     = 64
)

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
	still := map[int]bool{}
	inside := g.TilesIn([4]float64{float64(moving[0]), float64(moving[1]), float64(moving[2]), float64(moving[3])})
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
	gaps         []float64
	grid         Grid
	share        float64
	quiet        float64
	t0           float64
	t            float64
	Changes      int
	loops        bool
	earlyRegions bool
	Changed      bool
	started      bool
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

// Feed takes one sample of tile hashes at app time t. It returns nil while the watch goes on, and the verdict once the screen is
// still or only a loop moves.
func (w *StillWatch) Feed(t float64, tiles []uint32) *StillVerdict {
	if tiles == nil {
		return nil
	}
	if !w.started {
		w.started, w.t0 = true, t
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
	if w.earlyRegions {
		for len(w.motionTimes) != 0 && t-w.motionTimes[0] >= LoopHold {
			w.motionTimes = w.motionTimes[1:]
		}
		if len(moved) != 0 {
			w.motionTimes = append(w.motionTimes, t)
		}
	}
	if len(moved) != 0 {
		w.Changes++
		for _, i := range moved {
			w.changedAt[i] = t
		}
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
		return nil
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
	return nil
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
