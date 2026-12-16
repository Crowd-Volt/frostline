package observe

import (
	"cmp"
	"slices"
)

// The finer view of a still wait: the same pixels as the tiles, on cells of about 17 by 16 points. A tile is too coarse to say how
// much of the screen moves (a 22 pt spinner on a tile corner marks four tiles of 67 by 64 pt) and where. The cells measure the area
// that really moves, and name each moving place on its own.

// The cell grid.
const (
	CellColumns = 24
	CellRows    = 48
)

const (
	// smallShare is the largest share of the watched cells that small repeating motion may cover, wherever it is: a few spinners, a
	// caret, a blinking dot. Five 30 pt spinners cover about 4 % of an iPhone's content.
	smallShare = 0.06
	// smallChanges is how many times a cell must have changed before its motion counts as repeating.
	smallChanges = 3
	// episodeGap is the longest rest, in app seconds, inside one repeating motion (a caret blinks twice a second, a spinner turns
	// about once a second). A cell that rested longer starts over.
	episodeGap = 1.5
	// regionGap is how many cells apart two moving cells may be and still be one region.
	regionGap = 2
	// smallWidth by smallHeight points is the largest region called small: a caret, a spinner, a dot.
	smallWidth, smallHeight = 72, 72
)

// Hashes is one captured frame as the wait compares it: the tile hashes, and the cell hashes of the same pixels (nil when the
// reader makes none).
type Hashes struct {
	Tiles []uint32
	Cells []uint32
}

// MotionRegion is one place that kept changing: its rectangle [x y w h] in points, how many samples of the wait saw it change, and
// how big it is.
type MotionRegion struct {
	// Kind is "small" (a caret, a spinner, a dot), "area" (part of the watched screen) or "screen" (half of it or more).
	Kind    string
	Rect    [4]int
	Changes int
}

type cellTrack struct {
	last, since   float64
	total, inARow int
}

type cellWatch struct {
	last  []uint32
	cells []cellTrack
}

// feed notes which watched cells changed at app time t.
func (c *cellWatch) feed(t float64, hashes []uint32, watched func(cell int) bool) {
	if len(hashes) != CellColumns*CellRows {
		return
	}
	if c.cells == nil {
		c.cells = make([]cellTrack, len(hashes))
	}
	if c.last != nil {
		for i, hash := range hashes {
			if c.last[i] == hash || !watched(i) {
				continue
			}
			track := &c.cells[i]
			if track.total == 0 || t-track.last > episodeGap {
				track.since, track.inARow = t, 0
			}
			track.last = t
			track.total++
			track.inARow++
		}
	}
	c.last = hashes
}

// changedSince is the cells that changed after from.
func (c *cellWatch) changedSince(from float64) []int {
	var out []int
	for i := range c.cells {
		if c.cells[i].total != 0 && c.cells[i].last > from {
			out = append(out, i)
		}
	}
	return out
}

// repeating says whether everything that changed in the last hold is small motion that has been repeating for at least that hold:
// the cells together cover at most smallShare of the watched ones, and each has changed smallChanges times without a long rest. A
// new place that starts to change (content that loads, something that moves across the screen) is not repeating, so it breaks this.
func (c *cellWatch) repeating(t, hold float64, watchedCells int) ([]int, bool) {
	active := c.changedSince(t - hold)
	if len(active) == 0 || float64(len(active)) > smallShare*float64(watchedCells) {
		return nil, false
	}
	for _, i := range active {
		if track := &c.cells[i]; t-track.since < hold || track.inARow < smallChanges {
			return nil, false
		}
	}
	return active, true
}

// cellRect is the rectangle of one cell in points.
func (g Grid) cellRect(cell int) (x0, y0, x1, y1 int) {
	cw, ch := max(g.Width/CellColumns, 1), max((g.Height-g.StartRow)/CellRows, 1)
	cx, cy := cell%CellColumns, cell/CellColumns
	x0, y0 = cx*cw, g.StartRow+cy*ch
	x1, y1 = x0+cw, y0+ch
	if cx == CellColumns-1 {
		x1 = g.Width
	}
	if cy == CellRows-1 {
		y1 = g.Height
	}
	return x0, y0, x1, y1
}

// CellsIn is the cells a rectangle [x y w h] in points overlaps, in order.
func (g Grid) CellsIn(rect [4]float64) []int {
	var out []int
	x, y, w, h := rect[0], rect[1], rect[2], rect[3]
	for cell := range CellColumns * CellRows {
		x0, y0, x1, y1 := g.cellRect(cell)
		if x < float64(x1) && x+w > float64(x0) && y < float64(y1) && y+h > float64(y0) {
			out = append(out, cell)
		}
	}
	return out
}

// ChangedShare is the share of the cells whose hashes differ between two frames: 1 when either frame has no cell hashes.
func ChangedShare(a, b []uint32) float64 {
	if len(a) != CellColumns*CellRows || len(b) != len(a) {
		return 1
	}
	changed := 0
	for i := range a {
		if a[i] != b[i] {
			changed++
		}
	}
	return float64(changed) / float64(len(a))
}

// SameCells reports whether two frames' cell hashes agree on every cell of cells; false when either frame has no cell hashes.
func SameCells(a, b []uint32, cells []int) bool {
	if len(a) != CellColumns*CellRows || len(b) != len(a) || len(cells) == 0 {
		return false
	}
	for _, cell := range cells {
		if cell < 0 || cell >= len(a) || cell >= len(b) || a[cell] != b[cell] {
			return false
		}
	}
	return true
}

// tileOfCell is the tile the middle of a cell lies in.
func (g Grid) tileOfCell(cell int) int {
	x0, y0, x1, y1 := g.cellRect(cell)
	tw, th := g.cell()
	if tw <= 0 || th <= 0 {
		return 0
	}
	column := min((x0+x1)/2/tw, TileColumns-1)
	row := max(min(((y0+y1)/2-g.StartRow)/th, TileRows-1), 0)
	return row*TileColumns + column
}

// clusters joins cells at most regionGap apart into boxes [x0 y0 x1 y1 changes] in points; boxes that overlap are one.
func (g Grid) clusters(cells []int, changes func(cell int) int) [][5]int {
	left := map[int]bool{}
	for _, i := range cells {
		left[i] = true
	}
	var boxes [][5]int
	for _, start := range cells {
		if !left[start] {
			continue
		}
		delete(left, start)
		box := [5]int{g.Width, g.Height, 0, 0, 0}
		for queue := []int{start}; len(queue) != 0; {
			i := queue[len(queue)-1]
			queue = queue[:len(queue)-1]
			x0, y0, x1, y1 := g.cellRect(i)
			box = [5]int{min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1), max(box[4], changes(i))}
			cx, cy := i%CellColumns, i/CellColumns
			for y := max(cy-regionGap, 0); y <= min(cy+regionGap, CellRows-1); y++ {
				for x := max(cx-regionGap, 0); x <= min(cx+regionGap, CellColumns-1); x++ {
					if next := y*CellColumns + x; left[next] {
						delete(left, next)
						queue = append(queue, next)
					}
				}
			}
		}
		boxes = append(boxes, box)
	}
	for merged := true; merged; {
		merged = false
		for i := 0; i < len(boxes) && !merged; i++ {
			for j := i + 1; j < len(boxes); j++ {
				a, b := boxes[i], boxes[j]
				if a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3] {
					boxes[i] = [5]int{min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]), max(a[4], b[4])}
					boxes = slices.Delete(boxes, j, j+1)
					merged = true
					break
				}
			}
		}
	}
	return boxes
}

// regions names the places the cells make, the largest first.
func (g Grid) regions(cells []int, changes func(cell int) int, watchedCells int) []MotionRegion {
	boxes := g.clusters(cells, changes)
	area := func(b [5]int) int { return (b[2] - b[0]) * (b[3] - b[1]) }
	slices.SortStableFunc(boxes, func(a, b [5]int) int {
		return cmp.Or(cmp.Compare(area(b), area(a)), cmp.Compare(a[1], b[1]), cmp.Compare(a[0], b[0]))
	})
	cw, ch := max(g.Width/CellColumns, 1), max((g.Height-g.StartRow)/CellRows, 1)
	out := make([]MotionRegion, 0, len(boxes))
	for _, b := range boxes {
		region := MotionRegion{Rect: [4]int{b[0], b[1], b[2] - b[0], b[3] - b[1]}, Changes: b[4], Kind: "area"}
		switch {
		case region.Rect[2] <= smallWidth && region.Rect[3] <= smallHeight:
			region.Kind = "small"
		case 2*area(b) >= watchedCells*cw*ch:
			region.Kind = "screen"
		}
		out = append(out, region)
	}
	return out
}
