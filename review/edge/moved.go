package main

import (
	"cmp"
	"encoding/binary"
	"image"
	"math"
	"slices"
)

// A page that scrolls is mostly a picture the browser already has, some way up or down. So a frame may begin with a word that says:
// these cells show what the screen showed there before, moved by so many pixels (movedLevel). Only the rest of what changed
// goes as tiles: what came into view, and what stands still while the page moves under it. The page keeps the last frames it
// showed, because the frame this one starts from may not be its newest.
//
// Pages scroll by thirds of a point, and a moved picture only by whole ones. Each cell's remainder is kept (hist.off), so it never
// adds up: what the browser shows is at most half a pixel from where it is. A screen that rests is sent as it is, all of it.

const (
	movedLevel  = 255
	movedSharp  = 2  // what moved counts as this sharp at best: it is sent as it is once the screen rests
	mostKept    = 24 // frames on their way whose picture is kept
	sameEnough  = 16 // how much a pixel may differ in the mean and still be the same, moved: a JPEG's noise and half a pixel
	fewestMoved = 12 // cells: for fewer the search is not worth it
)

// hist is a frame as the page shows it, if it does: what the device showed, and how sharp and how far off each cell is there.
type hist struct {
	screen *image.RGBA
	bands  []int32 // bandsOf(screen)
	level  []uint8
	off    []float32 // the cell's picture is the device's at that many pixels further down
}

// bandsOf is each row of m in a few numbers: the mean green of every cellSize pixels. Two rows that look alike are alike in them.
func bandsOf(m *image.RGBA) []int32 {
	cols, rows := m.Rect.Dx()/cellSize, m.Rect.Dy()
	out := make([]int32, cols*rows)
	for y := range rows {
		row := m.Pix[y*m.Stride:]
		for c := range cols {
			var sum int32
			for x := c * cellSize * 4; x < (c+1)*cellSize*4; x += 8 {
				sum += int32(row[x+1])
			}
			out[y*cols+c] = sum / (cellSize / 2)
		}
	}
	return out
}

// scrolled is how far up the cells wanted moved between two pictures: what is at y now was at y+far. ok: something did.
func scrolled(was, now *hist, cols int, wanted []int) (far float64, ok bool) {
	high := now.screen.Rect.Dy()
	probes := make([]int32, 0, len(wanted)*cellSize/4) // places in bands
	for _, i := range wanted {
		for y := i / cols * cellSize; y < (i/cols+1)*cellSize; y += 4 {
			probes = append(probes, int32(y*cols+i%cols)) //nolint:gosec // a screen's rows
		}
	}
	score := func(d, step int) float64 {
		by, sum, n := int32(d*cols), int32(0), 0 //nolint:gosec // a screen's rows
		for k := 0; k < len(probes); k += step {
			at := probes[k]
			from := at + by
			if from < 0 || int(from) >= len(was.bands) {
				continue
			}
			diff := now.bands[at] - was.bands[from]
			sum += min(max(diff, -diff), 64)
			n++
		}
		if n*6*step < len(probes) {
			return math.MaxFloat64
		}
		// with less of it in both pictures there is less to go by
		return float64(sum)/float64(n) + 3*float64(len(probes))/float64(n*step)
	}
	// one probe in three finds the few likely ways, all of them the one
	type way struct {
		score float64
		by    int
	}
	var ways []way
	for d := -high * 3 / 4; d <= high*3/4; d++ {
		if v := score(d, 3); v < math.MaxFloat64 {
			ways = append(ways, way{v, d})
		}
	}
	if len(ways) == 0 {
		return 0, false
	}
	slices.SortFunc(ways, func(a, b way) int { return cmp.Compare(a.score, b.score) })
	best, whole := math.MaxFloat64, 0
	for _, w := range ways[:min(len(ways), 12)] {
		if v := score(w.by, 1); v < best {
			best, whole = v, w.by
		}
	}
	best = math.MaxFloat64
	step := max(1, len(wanted)/40)
	for third := -2; third <= 2; third++ {
		by, sum, n := float64(whole)+float64(third)/3, 0.0, 0
		for k := 0; k < len(wanted); k += step {
			if d, inside := unlike(was.screen, now.screen, wanted[k]%cols*cellSize, wanted[k]/cols*cellSize, by, cellSize); inside {
				sum += min(d, 40)
				n++
			}
		}
		if n > 0 && sum/float64(n) < best {
			best, far = sum/float64(n), by
		}
	}
	return far, best < math.MaxFloat64 && far != 0
}

// unlike is how much the size by size pixels of b at x, y differ in the mean from those of a further down by far.
func unlike(a, b *image.RGBA, x, y int, far float64, size int) (mean float64, inside bool) {
	whole := int(math.Floor(far))
	part := int32(math.Round((far - float64(whole)) * 256))
	if y+whole < 0 || y+whole+size+1 > a.Rect.Dy() {
		return 0, false
	}
	var sum int32
	for row := range size {
		up, down := a.Pix[(y+whole+row)*a.Stride+x*4:], a.Pix[min(y+whole+row+1, a.Rect.Dy()-1)*a.Stride+x*4:]
		is := b.Pix[(y+row)*b.Stride+x*4:]
		for i := 0; i < size*4; i += 4 {
			for c := range 3 {
				d := (int32(up[i+c])*(256-part)+int32(down[i+c])*part)>>8 - int32(is[i+c])
				sum += max(d, -d)
			}
		}
	}
	return float64(sum) / float64(size*size*3), true
}

func sameMoved(a, b *image.RGBA, x, y int, far float64) bool {
	const half = cellSize / 2
	for k := range 4 {
		if d, inside := unlike(a, b, x+k%2*half, y+k/2*half, far, half); !inside || d > sameEnough {
			return false
		}
	}
	return true
}

// move is one cell taken from the frame before: by whole pixels, what is left over, and how sharp it is there.
type move struct {
	by    int
	off   float32
	level uint8
}

// moves are those of the cells wanted that show what another part of the frame was shows; nil when the screen did not scroll.
func (g *grid) moves(was, now *hist, wanted []int) map[int]move {
	if was == nil || len(wanted) < fewestMoved || was.screen.Rect != now.screen.Rect {
		return nil
	}
	far, ok := scrolled(was, now, g.cols, wanted)
	if !ok {
		return nil
	}
	out := map[int]move{}
	for _, i := range wanted {
		x, y := i%g.cols, i/g.cols
		if !sameMoved(was.screen, now.screen, x*cellSize, y*cellSize, far) {
			continue
		}
		// it comes from one cell or from two, which may be off by different parts of a pixel
		first := (float64(y*cellSize) + far) / cellSize
		a := min(max(int(math.Floor(first)), 0), g.rows-1)
		b := min(max(int(math.Ceil(first)), 0), g.rows-1)
		from, other := a*g.cols+x, b*g.cols+x
		if first-float64(a) > 0.5 {
			from, other = other, from
		}
		want := far - float64(was.off[from])
		by := int(math.Round(want))
		if y*cellSize+by < 0 || min((y+1)*cellSize, g.size.Y)+by > g.size.Y {
			continue
		}
		out[i] = move{by: by, off: float32(float64(by) - want), level: max(movedSharp, was.level[from], was.level[other])}
	}
	if len(out)*8 < len(wanted) {
		return nil
	}
	return out
}

// sayMoved writes the cells that moved, and by how far: after the strip's head for each way the pixels, then a bit for every cell.
func (g *grid) sayMoved(cells map[int]move, base uint32) []byte {
	ways := map[int][]byte{}
	for i, m := range cells {
		if ways[m.by] == nil {
			ways[m.by] = make([]byte, (len(g.cells)+7)/8)
		}
		ways[m.by][i/8] |= 1 << (i % 8)
	}
	b := append(make([]byte, 0, stripHead+len(ways)*(2+(len(g.cells)+7)/8)), g.index)
	b = binary.BigEndian.AppendUint32(b, g.seq)
	b = binary.BigEndian.AppendUint32(b, base)
	b = append(b, movedLevel, uint8(len(ways)), 0, 0, 0, 0) //nolint:gosec // twelve ways at most
	for by, set := range ways {
		b = binary.BigEndian.AppendUint16(b, uint16(int16(by))) //nolint:gosec // a screen is no higher
		b = append(b, set...)
	}
	return b
}
