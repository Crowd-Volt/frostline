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
// larger than it came. All frames are one screen's, of the size screen, upright or on its side.
//
// The frames come from the device, where an app may have written them: a few KB can say that they are 60000 by 60000. So every one
// says its size first, and none is decoded unless all are as large as the first and no larger than the screen. One is decoded at a time.
func Sheet(frames []SheetFrame, screen image.Point) ([]byte, error) {
	if len(frames) == 0 || len(frames) > SheetMost {
		return nil, fmt.Errorf("a sheet takes 1 to %d pictures, not %d", SheetMost, len(frames))
	}
	size, err := sheetSize(frames, screen)
	if err != nil {
		return nil, err
	}
	w, h := size.X, size.Y
	columns, scale := sheetGrid(len(frames), w, h)
	tw, th := max(1, int(float64(w)*scale)), max(1, int(float64(h)*scale))
	lines := (len(frames) + columns - 1) / columns
	c := newCanvas(columns*(tw+sheetGap)+sheetGap, lines*(th+sheetBar+sheetGap)+sheetGap)
	c.rect(0, 0, c.w, c.h, color.RGBA{R: 236, G: 236, B: 240, A: 255})
	picture := image.NewRGBA(image.Rect(0, 0, w, h))
	for i, f := range frames {
		decoded, err := png.Decode(bytes.NewReader(f.PNG))
		if err != nil {
			return nil, fmt.Errorf("read picture %d: %w", i, err)
		}
		draw.Draw(picture, picture.Bounds(), decoded, decoded.Bounds().Min, draw.Src)
		x, y := sheetGap+i%columns*(tw+sheetGap), sheetGap+i/columns*(th+sheetBar+sheetGap)
		c.text(x, y+2, f.Label, color.RGBA{A: 255})
		shrink(c.img, image.Rect(x, y+sheetBar, x+tw, y+sheetBar+th), picture)
	}
	var out bytes.Buffer
	if err := png.Encode(&out, c.img); err != nil {
		return nil, fmt.Errorf("write the sheet: %w", err)
	}
	return out.Bytes(), nil
}

// sheetSize is the size that every frame says it has, read from their headers alone.
func sheetSize(frames []SheetFrame, screen image.Point) (image.Point, error) {
	var first image.Point
	for i, f := range frames {
		config, err := png.DecodeConfig(bytes.NewReader(f.PNG))
		if err != nil {
			return first, fmt.Errorf("read picture %d: %w", i, err)
		}
		size := image.Pt(config.Width, config.Height)
		if i == 0 {
			first = size
		}
		fits := size.X <= screen.X && size.Y <= screen.Y || size.X <= screen.Y && size.Y <= screen.X
		switch {
		case size.X < 1 || size.Y < 1 || !fits:
			return first, fmt.Errorf("picture %d says it is %d by %d, and the screen is %d by %d", i, size.X, size.Y, screen.X, screen.Y)
		case size != first:
			return first, fmt.Errorf("picture %d says it is %d by %d, and the first one %d by %d", i, size.X, size.Y, first.X, first.Y)
		}
	}
	return first, nil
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
