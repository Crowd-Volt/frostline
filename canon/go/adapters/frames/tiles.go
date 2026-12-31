package frames

import (
	"errors"
	"fmt"
	"hash/crc32"
	"io"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
)

const tileColumns, tileRows = 6, 12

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

// readRow fills row from r. whole is false when r holds fewer bytes.
func readRow(r io.Reader, row []byte) (whole bool, err error) {
	if _, err = io.ReadFull(r, row); errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return false, nil
	}
	return err == nil, err //nolint:wrapcheck // the caller names what it read
}

// ended reports whether r holds no more bytes.
func ended(r io.Reader) (bool, error) {
	more, err := readRow(r, make([]byte, 1))
	return !more && err == nil, err
}

// ReadTiles computes the same content grid and row subsampling as the legacy settle watch: no status rows, no scroll bar edge.
func ReadTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry) (Tiles, error) {
	return readTiles(capture, geometry, false, false)
}

// ReadWholeTiles hashes every pixel of the frame, the status bar and the scroll bar edge included (wait-stable --whole).
func ReadWholeTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry) (Tiles, error) {
	return readTiles(capture, geometry, true, false)
}

// top is the first row of the content: the rows above it are the status bar's.
func (t *Tiles) top() int { return observe.StatusRowsOf(int64(t.width), int64(t.height)) }

// Hashes are the tile hashes, row by row.
func (t *Tiles) Hashes() []uint32 { return append([]uint32(nil), t.hashes[:]...) }

// Cells are the cell hashes of the finer grid, row by row; nil unless the tiles were read with ReadStillTiles.
func (t *Tiles) Cells() []uint32 { return append([]uint32(nil), t.cells...) }

// ReadStillTiles is ReadTiles (whole: ReadWholeTiles) with the finer cell grid too, over the same rows and columns.
func ReadStillTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry, whole bool) (Tiles, error) {
	return readTiles(capture, geometry, whole, true)
}

// readTiles hashes the frame a row at a time as it is read: a tap reads the tiles of tens of frames of 1.4 MB, and a copy of each
// was most of what the core's garbage collector ran for.
func readTiles(capture *validated.Validated[validated.RGBA], geometry model.Geometry, whole, fine bool) (Tiles, error) {
	pixels, ok := capture.Value()
	size := pixels.Size()
	if !ok || int64(size.X) != geometry.Width || int64(size.Y) != geometry.Height ||
		size.X < tileColumns || size.Y < observe.StatusRows+tileRows {
		return Tiles{}, &model.InvalidValue{Field: "settle pixel dimensions"}
	}
	tiles := Tiles{width: size.X, height: size.Y}
	start, step, edge := tiles.top(), 2, scrollBarEdge
	if whole {
		start, step, edge = 0, 1, 0
	}
	grids := []rowGrid{newRowGrid(tiles.hashes[:], tileColumns, size.X/tileColumns, (size.Y-start)/tileRows, size.X-edge)}
	if fine {
		tiles.cells = make([]uint32, observe.CellColumns*observe.CellRows)
		grids = append(grids, newRowGrid(tiles.cells, observe.CellColumns, size.X/observe.CellColumns, (size.Y-start)/observe.CellRows, size.X-edge))
	}
	row, reader := make([]byte, size.X*4), pixels.Reader()
	for y := range size.Y {
		if full, err := readRow(reader, row); err != nil {
			return Tiles{}, fmt.Errorf("read settle pixels: %w", err)
		} else if !full {
			return Tiles{}, &model.InvalidValue{Field: "settle pixel size"}
		}
		if y < start {
			continue
		}
		for i := range grids {
			grids[i].add(row, y-start, step)
		}
	}
	if end, err := ended(reader); err != nil {
		return Tiles{}, fmt.Errorf("read settle pixels: %w", err)
	} else if !end {
		return Tiles{}, &model.InvalidValue{Field: "settle pixel size"}
	}
	return tiles, nil
}

// rowGrid hashes rows on a grid of cells, row by row of the grid. Its last row and column take what the division leaves.
type rowGrid struct {
	hashes                    []uint32
	columns, rows, wide, high int
	right                     int // the first column of pixels that is left out
}

func newRowGrid(hashes []uint32, columns, wide, high, right int) rowGrid {
	return rowGrid{hashes: hashes, columns: columns, rows: len(hashes) / columns, wide: max(wide, 1), high: max(high, 1), right: right}
}

// add hashes row, the y-th of the grid, when it is one of the step-th rows of its cells.
func (g *rowGrid) add(row []byte, y, step int) {
	line := min(y/g.high, g.rows-1)
	if (y-line*g.high)%step != 0 {
		return
	}
	for column := range g.columns {
		x0, x1 := min(column*g.wide, g.right), min((column+1)*g.wide, g.right)
		if column == g.columns-1 {
			x1 = g.right
		}
		cell := &g.hashes[line*g.columns+column]
		*cell = crc32.Update(*cell, crc32.IEEETable, row[x0*4:x1*4])
	}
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
	tw, th := t.width/tileColumns, (t.height-t.top())/tileRows
	x0, y0 := left*tw, t.top()+top*th
	x1, y1 := (right+1)*tw, t.top()+(bottom+1)*th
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
	above := int64(t.top())
	tw, th := int64(t.width/tileColumns), (int64(t.height)-above)/tileRows
	for i, sum := range t.hashes {
		if sum == base.hashes[i] {
			continue
		}
		col, row := i%tileColumns, i/tileColumns
		if region != nil {
			x0, y0 := int64(col)*tw, above+int64(row)*th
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
