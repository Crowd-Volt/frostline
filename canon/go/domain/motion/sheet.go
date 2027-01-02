package motion

import (
	"bytes"
	"fmt"
	"image"
	"image/color"
	"image/draw"
	"image/png"
	"math"
)

// SheetFrame is one picture of a contact sheet and what is written above it.
type SheetFrame struct {
	Label string
	PNG   []byte
}

const (
	// sheetSide is the longest side of a sheet: what the models that read pictures take without making them smaller.
	sheetSide = 1568
	sheetGap  = 8
	sheetBar  = 22 // the line of text over each picture
	// SheetMost is how many pictures one sheet takes: more would be too small to read.
	SheetMost = 24
)

// Sheet draws frames side by side and line by line, in order, into one PNG: as many in a line as makes each the largest, and never
// larger than it came. All frames are one screen's: the first says how large they are.
func Sheet(frames []SheetFrame) ([]byte, error) {
	if len(frames) == 0 || len(frames) > SheetMost {
		return nil, fmt.Errorf("a sheet takes 1 to %d pictures, not %d", SheetMost, len(frames))
	}
	pictures := make([]*image.RGBA, len(frames))
	for i, f := range frames {
		decoded, err := png.Decode(bytes.NewReader(f.PNG))
		if err != nil {
			return nil, fmt.Errorf("read picture %d: %w", i, err)
		}
		pictures[i] = image.NewRGBA(image.Rect(0, 0, decoded.Bounds().Dx(), decoded.Bounds().Dy()))
		draw.Draw(pictures[i], pictures[i].Bounds(), decoded, decoded.Bounds().Min, draw.Src)
	}
	w, h := pictures[0].Bounds().Dx(), pictures[0].Bounds().Dy()
	columns, scale := sheetGrid(len(frames), w, h)
	tw, th := max(1, int(float64(w)*scale)), max(1, int(float64(h)*scale))
	lines := (len(frames) + columns - 1) / columns
	c := newCanvas(columns*(tw+sheetGap)+sheetGap, lines*(th+sheetBar+sheetGap)+sheetGap)
	c.rect(0, 0, c.w, c.h, color.RGBA{R: 236, G: 236, B: 240, A: 255})
	for i, picture := range pictures {
		x, y := sheetGap+i%columns*(tw+sheetGap), sheetGap+i/columns*(th+sheetBar+sheetGap)
		c.text(x, y+2, frames[i].Label, color.RGBA{A: 255})
		shrink(c.img, image.Rect(x, y+sheetBar, x+tw, y+sheetBar+th), picture)
	}
	var out bytes.Buffer
	if err := png.Encode(&out, c.img); err != nil {
		return nil, fmt.Errorf("write the sheet: %w", err)
	}
	return out.Bytes(), nil
}

// sheetGrid is how many pictures of w by h go in a line, and their scale.
func sheetGrid(n, w, h int) (columns int, scale float64) {
	for c := 1; c <= n; c++ {
		lines := (n + c - 1) / c
		across := (float64(sheetSide-sheetGap)/float64(c) - sheetGap) / float64(w)
		down := (float64(sheetSide-sheetGap)/float64(lines) - sheetGap - sheetBar) / float64(h)
		if s := min(1, across, down); s > scale {
			columns, scale = c, s
		}
	}
	return columns, scale
}

// shrink draws from into the area at of to, each pixel the mean of those it stands for.
func shrink(to *image.RGBA, at image.Rectangle, from *image.RGBA) {
	w, h := from.Bounds().Dx(), from.Bounds().Dy()
	for y := range at.Dy() {
		top, bottom := y*h/at.Dy(), max(y*h/at.Dy()+1, int(math.Ceil(float64((y+1)*h)/float64(at.Dy()))))
		for x := range at.Dx() {
			left, right := x*w/at.Dx(), max(x*w/at.Dx()+1, int(math.Ceil(float64((x+1)*w)/float64(at.Dx()))))
			var sum [3]int
			for yy := top; yy < min(bottom, h); yy++ {
				row := from.Pix[yy*from.Stride+left*4 : yy*from.Stride+min(right, w)*4]
				for k := 0; k < len(row); k += 4 {
					sum[0], sum[1], sum[2] = sum[0]+int(row[k]), sum[1]+int(row[k+1]), sum[2]+int(row[k+2])
				}
			}
			n := (min(bottom, h) - top) * (min(right, w) - left)
			to.SetRGBA(at.Min.X+x, at.Min.Y+y, color.RGBA{R: mean(sum[0], n), G: mean(sum[1], n), B: mean(sum[2], n), A: 255})
		}
	}
}

func mean(sum, n int) uint8 { return uint8((sum + n/2) / n) } //nolint:gosec // the mean of bytes is a byte
