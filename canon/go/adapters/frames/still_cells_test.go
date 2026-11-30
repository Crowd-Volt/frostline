package frames_test

import (
	"bytes"
	"crypto/sha256"
	"image"
	"slices"
	"testing"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// stillRead is a grey 402x874 capture with white boxes [x y w h], read with the finer cells a still wait uses.
func stillRead(t *testing.T, whole bool, boxes ...[4]int) *frames.Tiles {
	t.Helper()
	const width, height = 402, 874
	raw := bytes.Repeat([]byte{128}, width*height*4)
	for _, b := range boxes {
		for row := b[1]; row < b[1]+b[3]; row++ {
			for i := (row*width + b[0]) * 4; i < (row*width+b[0]+b[2])*4; i++ {
				raw[i] = 255
			}
		}
	}
	checked, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), image.Pt(width, height), int64(len(raw)),
		guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	tiles, err := frames.ReadStillTiles(&checked, model.Geometry{Width: width, Height: height, Orientation: model.Portrait}, whole)
	if err != nil {
		t.Fatal(err)
	}
	return &tiles
}

func changedCells(a, b *frames.Tiles) []int {
	x, y := a.Cells(), b.Cells()
	var out []int
	for i := range x {
		if x[i] != y[i] {
			out = append(out, i)
		}
	}
	return out
}

// The cells measure what moves: a 2 x 22 pt caret is a column of cells, the status bar and the scroll bar's edge are none, and
// the whole-frame read sees both.
func TestStillCellsMeasureWhatMoves(t *testing.T) {
	t.Parallel()
	plain := stillRead(t, false)
	if len(plain.Cells()) != observe.CellColumns*observe.CellRows {
		t.Fatalf("%d cells", len(plain.Cells()))
	}
	// the caret's box on Wikipedia's search field: x 50, y 496, 2 by 22
	caret := changedCells(plain, stillRead(t, false, [4]int{50, 496, 2, 22}))
	if want := []int{24*24 + 3, 25*24 + 3, 26*24 + 3}; !slices.Equal(caret, want) {
		t.Errorf("a caret changed cells %v, want %v", caret, want)
	}
	clockAndScrollBar := [][4]int{{54, 21, 39, 22}, {396, 300, 4, 100}}
	if got := changedCells(plain, stillRead(t, false, clockAndScrollBar...)); len(got) != 0 {
		t.Errorf("the status bar and the scroll bar edge changed cells %v", got)
	}
	if got := changedCells(stillRead(t, true), stillRead(t, true, clockAndScrollBar...)); len(got) == 0 {
		t.Error("the whole frame did not see the clock and the edge")
	}
	// the last row and column take what the division leaves
	corner := changedCells(plain, stillRead(t, false, [4]int{390, 872, 2, 2}))
	if want := []int{observe.CellColumns*observe.CellRows - 1}; !slices.Equal(corner, want) {
		t.Errorf("the bottom right corner changed cells %v, want %v", corner, want)
	}
	// the tiles are the ones every other read computes
	read := stillRead(t, false, [4]int{50, 496, 2, 22})
	if bytes := read.Hashes(); len(bytes) != observe.TileColumns*observe.TileRows {
		t.Errorf("%d tiles", len(bytes))
	}
}
