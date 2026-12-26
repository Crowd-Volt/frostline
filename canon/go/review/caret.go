package review

import (
	"math"
	"slices"
)

// The cursor of a field that has the focus blinks: it is in one picture and not in the other, and says nothing about a version.
const (
	caretWide  = 5 // points, with its soft edges
	caretLeast = 10
	caretMost  = 48
)

// withoutCaret is b with the cursor of its fields as it is in a: where all that differs in a field is one thin upright bar.
func withoutCaret(a, b *Screen) *Screen {
	var rgb []byte
	w, h := b.Picture.W, b.Picture.H
	for i := range b.Tree {
		f := b.Tree[i].Frame
		if kindOf(b.Tree[i].Class) != "Field" || f.area() == 0 {
			continue
		}
		x0, y0 := max(0, int(math.Floor(f[0]))), max(0, int(math.Floor(f[1])))
		x1, y1 := min(w, int(math.Ceil(f.right()))), min(h, int(math.Ceil(f.bottom())))
		box := [4]int{x1, y1, -1, -1} // left, top, right and bottom of what differs
		for y := y0; y < y1; y++ {
			for x := x0; x < x1; x++ {
				if at := y*w + x; apart(a.Picture, at, b.Picture, at) {
					box = [4]int{min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)}
				}
			}
		}
		if box[2] < 0 || !isBar(box) {
			continue
		}
		if rgb == nil {
			rgb = slices.Clone(b.Picture.rgb)
		}
		for y := box[1]; y <= box[3]; y++ {
			from, to := (y*w+box[0])*3, (y*w+box[2]+1)*3
			copy(rgb[from:to], a.Picture.rgb[from:to])
		}
	}
	if rgb == nil {
		return b
	}
	out := *b
	out.Picture = &Picture{rgb: rgb, W: w, H: h}
	return &out
}

// isBar is whether left, top, right and bottom are those of a thin upright bar.
func isBar(box [4]int) bool {
	wide, tall := box[2]-box[0]+1, box[3]-box[1]+1
	return wide <= caretWide && tall >= caretLeast && tall <= caretMost && tall >= 3*wide
}

// onlyCaret is whether all these pixels of the old version are the cursor of one of its fields: of a field that moved too, and of a cursor
// that is in both pictures and fades.
func (c *pair) onlyCaret(pixels []int) bool {
	box := [4]int{c.w, c.h, -1, -1}
	for _, k := range pixels {
		x, y := k%c.w, k/c.w
		box = [4]int{min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)}
	}
	return isBar(box) && slices.ContainsFunc(c.a.Tree, func(e Element) bool {
		return kindOf(e.Class) == "Field" && holds(&e.Frame, box[0], box[1]) && holds(&e.Frame, box[2], box[3])
	})
}
