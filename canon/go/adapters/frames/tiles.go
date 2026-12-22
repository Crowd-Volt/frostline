package frames

import (
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"sync"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
)

const tileColumns, tileRows, statusRows = 6, 12, 100

// scrollBarEdge is the width of the right edge the content tiles leave out: a scroll bar fades there for about a second after a
// push, and the screen is not moving (#1677; MEASURED on lab 4: a Settings push settled 1540 -> 1156 ms with the edge out).
const scrollBarEdge = 8

// Tiles caches the content tile hashes of a checked capture.
type Tiles struct {
	// cells are the same pixels hashed on the finer grid a wait names and measures movement on (observe.CellColumns by CellRows).
	cells         []uint32
	width, height int
	hashes        [tileColumns * tileRows]uint32
}

// tileBuffers keeps the pixel buffers readTiles hashes from. A tap reads the tiles of tens of frames of 1.4 MB, and a fresh buffer
// for each, grown by io.ReadAll, was most of what the core's garbage collector ran for.
var tileBuffers sync.Pool

// readPixels fills body from r. whole is false when r holds fewer or more bytes than body.
func readPixels(r io.Reader, body []byte) (whole bool, err error) {
	if _, err = io.ReadFull(r, body); errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return false, nil
	} else if err != nil {
		return false, err //nolint:wrapcheck // the caller names what it read
	}
	var more [1]byte
	if _, err = io.ReadFull(r, more[:]); errors.Is(err, io.EOF) {
		return true, nil
	}
	return false, err //nolint:wrapcheck // the caller names what it read
}

// ReadTiles computes the same content grid and row subsampling as the legacy settle watch: no status rows, no scroll bar edge.
func ReadTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry) (Tiles, error) {
	return readTiles(capture, geometry, false, false)
}

// ReadWholeTiles hashes every pixel of the frame, the status bar and the scroll bar edge included (wait-stable --whole).
func ReadWholeTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry) (Tiles, error) {
	return readTiles(capture, geometry, true, false)
}

// Hashes are the tile hashes, row by row.
func (t *Tiles) Hashes() []uint32 { return append([]uint32(nil), t.hashes[:]...) }

// Cells are the cell hashes of the finer grid, row by row; nil unless the tiles were read with ReadStillTiles.
func (t *Tiles) Cells() []uint32 { return append([]uint32(nil), t.cells...) }

// ReadStillTiles is ReadTiles (whole: ReadWholeTiles) with the finer cell grid too, over the same rows and columns.
func ReadStillTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry, whole bool) (Tiles, error) {
	return readTiles(capture, geometry, whole, true)
}

func readTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry, whole, fine bool) (Tiles, error) {
	pixels, ok := capture.Value()
	size := pixels.Size()
	if !ok || int64(size.X) != geometry.Width || int64(size.Y) != geometry.Height ||
		size.X < tileColumns || size.Y < statusRows+tileRows {
		return Tiles{}, &model.InvalidValue{Field: "settle pixel dimensions"}
	}
	buffer, _ := tileBuffers.Get().(*[]byte)
	if buffer == nil {
		buffer = new([]byte)
	}
	defer tileBuffers.Put(buffer) // only the hashes outlive the call
	if need := size.X * size.Y * 4; cap(*buffer) < need {
		*buffer = make([]byte, need)
	} else {
		*buffer = (*buffer)[:need]
	}
	body := *buffer
	if whole, err := readPixels(pixels.Reader(), body); err != nil {
		return Tiles{}, fmt.Errorf("read settle pixels: %w", err)
	} else if !whole {
		return Tiles{}, &model.InvalidValue{Field: "settle pixel size"}
	}
	tiles := Tiles{width: size.X, height: size.Y}
	start, step, edge := statusRows, 2, scrollBarEdge
	if whole {
		start, step, edge = 0, 1, 0
	}
	tw, th := tiles.width/tileColumns, (tiles.height-start)/tileRows
	for ty := range tileRows {
		y0 := start + ty*th
		y1 := y0 + th
		if ty == tileRows-1 {
			y1 = tiles.height
		}
		for y := y0; y < y1; y += step {
			for tx := range tileColumns {
				x0, x1 := tx*tw, (tx+1)*tw
				if tx == tileColumns-1 {
					x1 = tiles.width - edge
				}
				index := ty*tileColumns + tx
				tiles.hashes[index] = crc32.Update(tiles.hashes[index], crc32.IEEETable, body[(y*tiles.width+x0)*4:(y*tiles.width+x1)*4])
			}
		}
	}
	if fine {
		tiles.cells = readCells(body, tiles.width, tiles.height, start, step, edge)
	}
	return tiles, nil
}

// readCells hashes the rows from start, every step-th one, without the right edge, on the cell grid. The grid's last row and column
// take what the division leaves.
func readCells(body []byte, width, height, start, step, edge int) []uint32 {
	cells := make([]uint32, observe.CellColumns*observe.CellRows)
	cw, ch := max(width/observe.CellColumns, 1), max((height-start)/observe.CellRows, 1)
	for cy := range observe.CellRows {
		y0 := min(start+cy*ch, height)
		y1 := min(y0+ch, height)
		if cy == observe.CellRows-1 {
			y1 = height
		}
		for y := y0; y < y1; y += step {
			for cx := range observe.CellColumns {
				x0, x1 := min(cx*cw, width-edge), min((cx+1)*cw, width-edge)
				if cx == observe.CellColumns-1 {
					x1 = width - edge
				}
				index := cy*observe.CellColumns + cx
				cells[index] = crc32.Update(cells[index], crc32.IEEETable, body[(y*width+x0)*4:(y*width+x1)*4])
			}
		}
	}
	return cells
}

// Diff reports the damaged grid cells and their bounding rectangle.
func (t *Tiles) Diff(previous *Tiles) (model.PixelDiff, error) {
	if previous.width != t.width || previous.height != t.height {
		return model.PixelDiff{}, nil
	}
	var changed []int64
	left, top, right, bottom := tileColumns, tileRows, -1, -1
	for i, sum := range t.hashes {
		if sum == previous.hashes[i] {
			continue
		}
		changed = append(changed, int64(i))
		col, row := i%tileColumns, i/tileColumns
		left, top, right, bottom = min(left, col), min(top, row), max(right, col), max(bottom, row)
	}
	if len(changed) == 0 {
		return model.PixelDiff{}, nil
	}
	tw, th := t.width/tileColumns, (t.height-statusRows)/tileRows
	x0, y0 := left*tw, statusRows+top*th
	x1, y1 := (right+1)*tw, statusRows+(bottom+1)*th
	if right == tileColumns-1 {
		x1 = t.width
	}
	if bottom == tileRows-1 {
		y1 = t.height
	}
	damage, err := model.NewTileDamage(changed, tileColumns*tileRows)
	if err != nil {
		return model.PixelDiff{}, fmt.Errorf("compute settle tile damage: %w", err)
	}
	return model.PixelDiff{TileDamage: &damage, Changed: &model.Rect{X: int64(x0), Y: int64(y0),
		Width: int64(x1 - x0), Height: int64(y1 - y0), Space: model.SpaceDisplay}}, nil
}

// ChangedOutside says whether any content tile differs between base and these pixels, leaving out the tiles that region
// touches (Python's tiles_in). known is false when the two cannot be compared: either is empty or their sizes differ.
func (t *Tiles) ChangedOutside(base *Tiles, region *model.Rect) (changed, known bool) {
	if t.width == 0 || base.width != t.width || base.height != t.height {
		return false, false
	}
	tw, th := int64(t.width/tileColumns), int64((t.height-statusRows)/tileRows)
	for i, sum := range t.hashes {
		if sum == base.hashes[i] {
			continue
		}
		col, row := i%tileColumns, i/tileColumns
		if region != nil {
			x0, y0 := int64(col)*tw, statusRows+int64(row)*th
			x1, y1 := x0+tw, y0+th
			if col == tileColumns-1 {
				x1 = int64(t.width)
			}
			if row == tileRows-1 {
				y1 = int64(t.height)
			}
			if region.X < x1 && region.X+region.Width > x0 && region.Y < y1 && region.Y+region.Height > y0 {
				continue
			}
		}
		return true, true
	}
	return false, true
}
