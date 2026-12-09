package lookdiff

import "bytes"

const gap = 8

var (
	background = []byte{24, 24, 24, 255}
	red        = []byte{255, 40, 40, 255}
)

// DiffPicture is the old picture dimmed, every differing pixel red, and the regions boxed in red.
func DiffPicture(oldPix, newPix []byte, w, h int, boxes []Region) []byte {
	return MarkPicture(oldPix, w, h, func(i int) bool { return !bytes.Equal(oldPix[i:i+3], newPix[i:i+3]) }, boxes)
}

// MarkPicture is pix dimmed, every pixel changed names (by its offset in pix) red, and the regions boxed in red.
func MarkPicture(pix []byte, w, h int, changed func(offset int) bool, boxes []Region) []byte {
	out := bytes.Clone(pix)
	dim := func(v byte) byte { return v/3 + 160 }
	for i := 0; i < w*h*4; i += 4 {
		if changed(i) {
			copy(out[i:i+4], red)
		} else {
			out[i], out[i+1], out[i+2] = dim(pix[i]), dim(pix[i+1]), dim(pix[i+2])
		}
	}
	paint := func(x, y int) { copy(out[(y*w+x)*4:(y*w+x)*4+4], red) }
	for _, g := range boxes {
		x0, y0, x1, y1 := g.X, g.Y, min(w, g.X+g.W)-1, min(h, g.Y+g.H)-1
		for x := x0; x <= x1; x++ {
			paint(x, y0)
			paint(x, y1)
		}
		for y := y0; y <= y1; y++ {
			paint(x0, y)
			paint(x1, y)
		}
	}
	return out
}

// SideBySide lays equal-size panels left to right with a gap and returns the new width.
func SideBySide(panels [][]byte, w, h int) (int, int, []byte) {
	width := len(panels)*w + (len(panels)-1)*gap
	out := bytes.Repeat(background, width*h)
	for k, p := range panels {
		ox := k * (w + gap)
		for y := range h {
			copy(out[(y*width+ox)*4:], p[y*w*4:(y+1)*w*4])
		}
	}
	return width, h, out
}

// Shrink keeps every factor-th pixel each way: a contact sheet is for finding the step, not for reading it.
func Shrink(rgba []byte, w, h, factor int) (int, int, []byte) {
	nw, nh := w/factor, h/factor
	out := make([]byte, nw*nh*4)
	for y := range nh {
		src := rgba[y*factor*w*4 : (y*factor*w+w)*4]
		for x := range nw {
			copy(out[(y*nw+x)*4:(y*nw+x)*4+4], src[x*factor*4:x*factor*4+4])
		}
	}
	return nw, nh, out
}

// Tile is a picture of a contact sheet.
type Tile struct {
	Pix []byte
	W   int
	H   int
}

// ContactSheet puts equal-size tiles in a grid of up to five columns and returns it as a PNG, or nil when there are none.
func ContactSheet(tiles []Tile) []byte {
	if len(tiles) == 0 {
		return nil
	}
	tw, th := tiles[0].W, tiles[0].H
	cols := min(5, len(tiles))
	rows := (len(tiles) + cols - 1) / cols
	width, height := cols*tw+(cols+1)*gap, rows*th+(rows+1)*gap
	out := bytes.Repeat(background, width*height)
	for k, t := range tiles {
		ox, oy := gap+(k%cols)*(tw+gap), gap+(k/cols)*(th+gap)
		for y := range t.H {
			copy(out[((oy+y)*width+ox)*4:], t.Pix[y*t.W*4:(y+1)*t.W*4])
		}
	}
	return EncodePNG(width, height, out)
}
