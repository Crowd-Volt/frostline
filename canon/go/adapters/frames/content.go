package frames

import (
	"bytes"
	"fmt"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// Content is the content rows of a checked capture (everything below the status bar), whole rows as the display holds them. The
// tap-ready wait compares one capture with the next pixel by pixel: a text caret changes a few pixels, and only the exact box of
// what changed tells it from a screen that is moving.
type Content struct {
	rows          []byte
	width, height int
}

// ReadContent keeps the content rows of a capture, which must be a display of this geometry.
func ReadContent(capture *validated.Validated[validated.RGBA], geometry model.Geometry) (Content, error) {
	pixels, ok := capture.Value()
	size := pixels.Size()
	if !ok || int64(size.X) != geometry.Width || int64(size.Y) != geometry.Height || size.X < 1 || size.Y <= observe.StatusRows {
		return Content{}, &model.InvalidValue{Field: "content pixel dimensions"}
	}
	body, reader := make([]byte, size.X*size.Y*4), pixels.Reader()
	whole, err := readRow(reader, body)
	if whole {
		whole, err = ended(reader)
	}
	if err != nil {
		return Content{}, fmt.Errorf("read content pixels: %w", err)
	}
	if !whole {
		return Content{}, &model.InvalidValue{Field: "content pixel size"}
	}
	return Content{width: size.X, height: size.Y, rows: body[observe.StatusRowsOf(geometry.Width, geometry.Height)*size.X*4:]}, nil
}

// caretRows is how many rows may have changed for the change to still have an exact box: a taller change is never a caret
// (Python's BLINK_LONG).
const caretRows = 64

// ChangeBox is the box of the pixels that differ from the previous capture (Python's _flow_change_bounds): changed is false when
// no content pixel differs, or the captures cannot be compared. When more than caretRows rows differ the box spans the width of the
// display and the rows that changed, because no caret can be that tall and the columns are not scanned.
func (c *Content) ChangeBox(previous *Content) (box model.Rect, changed bool) {
	if c.width == 0 || previous.width != c.width || previous.height != c.height {
		return model.Rect{}, false
	}
	stride := c.width * 4
	first, last := -1, -1
	above := observe.StatusRowsOf(int64(c.width), int64(c.height))
	for row := range c.height - above {
		if bytes.Equal(c.rows[row*stride:(row+1)*stride], previous.rows[row*stride:(row+1)*stride]) {
			continue
		}
		if first < 0 {
			first = row
		}
		last = row
	}
	if first < 0 {
		return model.Rect{}, false
	}
	box = model.Rect{Y: int64(above + first), Height: int64(last - first + 1), Width: int64(c.width), Space: model.SpaceDisplay}
	if last-first+1 > caretRows {
		return box, true
	}
	left, right := c.width, 0
	for row := first; row <= last; row++ {
		now, then := c.rows[row*stride:(row+1)*stride], previous.rows[row*stride:(row+1)*stride]
		for x := range c.width {
			if !bytes.Equal(now[x*4:x*4+4], then[x*4:x*4+4]) {
				left = min(left, x)
				break
			}
		}
		for x := c.width - 1; x >= 0; x-- {
			if !bytes.Equal(now[x*4:x*4+4], then[x*4:x*4+4]) {
				right = max(right, x+1)
				break
			}
		}
	}
	box.X, box.Width = int64(left), int64(right-left)
	return box, true
}
