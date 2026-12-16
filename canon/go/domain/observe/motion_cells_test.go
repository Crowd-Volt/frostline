package observe

import (
	"slices"
	"testing"
)

func TestCellsInAndSameCells(t *testing.T) {
	g := Grid{Width: 402, Height: 874, StartRow: 54}
	// cells are 16 by 17 points from row 54: [80,590,40,20] spans columns 5..7 and rows 31..32
	cells := g.CellsIn([4]float64{80, 590, 40, 20})
	want := []int{31*CellColumns + 5, 31*CellColumns + 6, 31*CellColumns + 7, 32*CellColumns + 5, 32*CellColumns + 6, 32*CellColumns + 7}
	if !slices.Equal(cells, want) {
		t.Fatalf("cells %v, want %v", cells, want)
	}
	a, b := make([]uint32, CellColumns*CellRows), make([]uint32, CellColumns*CellRows)
	b[0] = 1 // a cell outside the rectangle
	if !SameCells(a, b, cells) {
		t.Fatal("a change outside the cells counted")
	}
	b[want[3]] = 1
	if SameCells(a, b, cells) {
		t.Fatal("a change inside the cells was missed")
	}
	if SameCells(nil, b, cells) || SameCells(a, a, nil) {
		t.Fatal("no cell hashes, or no cells, cannot be the same")
	}
}

func TestChangedShare(t *testing.T) {
	a := make([]uint32, CellColumns*CellRows)
	b := slices.Clone(a)
	if got := ChangedShare(a, b); got != 0 {
		t.Fatalf("same frames: %v", got)
	}
	for i := range len(b) / 2 {
		b[i] = 1
	}
	if got := ChangedShare(a, b); got != 0.5 {
		t.Fatalf("half changed: %v", got)
	}
	if got := ChangedShare(a, nil); got != 1 {
		t.Fatalf("no cells: %v", got)
	}
}
