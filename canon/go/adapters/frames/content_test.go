package frames

import (
	"testing"

	"frostline/domain/model"
	"frostline/domain/observe"
)

func plainContent() Content {
	return Content{width: 402, height: 874, rows: make([]byte, 402*4*(874-observe.StatusRows))}
}

// paint changes the box x, y, w, h (display points) of a content capture.
func (c *Content) paint(x, y, w, h int) {
	for row := y; row < y+h; row++ {
		for px := x; px < x+w; px++ {
			c.rows[((row-observe.StatusRows)*c.width+px)*4] ^= 0xff
		}
	}
}

// A caret changes a few pixels. The box of what changed is exact, so the tap-ready wait can tell it from a screen that moves.
func TestChangeBoxIsTheExactBoxOfWhatChanged(t *testing.T) {
	before := plainContent()
	after := plainContent()
	after.paint(85, 497, 2, 24)
	box, changed := after.ChangeBox(&before)
	if want := (model.Rect{X: 85, Y: 497, Width: 2, Height: 24, Space: model.SpaceDisplay}); !changed || box != want {
		t.Fatalf("a caret: %+v, changed %v, want %+v", box, changed, want)
	}
	// two separate changes in one capture: the box that holds both
	after.paint(300, 520, 1, 3)
	box, _ = after.ChangeBox(&before)
	if want := (model.Rect{X: 85, Y: 497, Width: 216, Height: 26, Space: model.SpaceDisplay}); box != want {
		t.Fatalf("two changes: %+v, want %+v", box, want)
	}
}

func TestChangeBoxLeavesOutTheStatusBarAndSeesTheScrollBarEdge(t *testing.T) {
	before := plainContent()
	same := plainContent()
	if _, changed := same.ChangeBox(&before); changed {
		t.Fatal("equal captures changed")
	}
	// the status rows are not in a Content at all: a tile change there is not content, whatever it is
	edge := plainContent()
	edge.paint(398, 300, 3, 40)
	box, changed := edge.ChangeBox(&before)
	if !changed || box.X != 398 || box.Width != 3 {
		t.Fatalf("the scroll bar edge is content here, as it is for Python's wait: %+v, %v", box, changed)
	}
}

// More than 64 rows is never a caret: the box spans the width and the rows that changed, and the columns are not scanned.
func TestChangeBoxOfATallChangeSpansTheWidth(t *testing.T) {
	before := plainContent()
	tall := plainContent()
	tall.paint(10, 200, 5, 65)
	box, changed := tall.ChangeBox(&before)
	if want := (model.Rect{X: 0, Y: 200, Width: 402, Height: 65, Space: model.SpaceDisplay}); !changed || box != want {
		t.Fatalf("a 65 row change: %+v, %v, want %+v", box, changed, want)
	}
	exact := plainContent()
	exact.paint(10, 200, 5, 64)
	if box, _ = exact.ChangeBox(&before); box.X != 10 || box.Width != 5 {
		t.Fatalf("a 64 row change keeps its exact columns: %+v", box)
	}
}

func TestChangeBoxOfCapturesThatCannotBeCompared(t *testing.T) {
	var none Content
	some := plainContent()
	if _, changed := some.ChangeBox(&none); changed {
		t.Fatal("compared with a capture that never happened")
	}
	if _, changed := none.ChangeBox(&some); changed {
		t.Fatal("compared a capture that never happened")
	}
	small := Content{width: 200, height: 874, rows: make([]byte, 200*4*(874-observe.StatusRows))}
	if _, changed := some.ChangeBox(&small); changed {
		t.Fatal("compared captures of two sizes")
	}
}
