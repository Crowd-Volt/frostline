package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"image"
	"image/draw"
	"image/jpeg"
	"maps"
	"sync"
	"time"
)

// A device's screen goes to a page as frames. A frame is the screen at one moment: every part of it that differs from what the
// page last said it shows, in a few packets that may come on any connection in any order. The page shows a frame whole or not at
// all, so it never shows a mix of two screens; when one packet is late, the next frame, which needs none of the last one's, takes
// its place. A frame is as coarse as it must be to go at once. When the screen rests, sharper parts of the same picture follow,
// and those may come one by one.
//
// The screen is a grid of cells, cellSize points square. A tile is cellSize by cellSize pixels that cover span by span cells. The
// tiles of one packet are one JPEG, under each other (a browser takes about a millisecond to decode one, however small). It goes
// without its header: that of a level is always the same but for the height, and the page is told it once.

const (
	cellSize   = 32
	packetHead = 9  // kind, number, clock
	stripHead  = 15 // device, seq, base, level, how many tiles, part, parts
	tileHead   = 4  // x, y, mask
	mostTiles  = 255
	mostWide   = 255 * cellSize
	mostPixels = 8 << 20 // of one screen: 32 MiB in memory
	restAfter  = 140 * time.Millisecond
	passTime   = 90 * time.Millisecond // a frame takes about this much of the link
	leastFrame = 6 << 10
	firstSharp = 2 // the coarsest level a screen that rests is sharpened to: its text can be read
	sharpSoon  = 500 * time.Millisecond
	restedFor  = 250 * time.Millisecond // what moves after that long is news: the page waits for its first picture
)

type detail struct {
	span, quality int
	head          []byte
}

// details are the levels, the sharpest first.
var details = sync.OnceValue(func() []*detail {
	all := []*detail{{span: 1, quality: 78}, {span: 1, quality: 55}, {span: 1, quality: 32}, {span: 2, quality: 45}, {span: 2, quality: 25},
		{span: 3, quality: 35}, {span: 4, quality: 36}, {span: 4, quality: 18}}
	for _, d := range all {
		raw := encodeTiles(image.NewRGBA(image.Rect(0, 0, cellSize, cellSize)), d.quality)
		d.head = bytes.Clone(raw[:scanStart(raw)])
	}
	return all
})

func encodeTiles(m image.Image, quality int) []byte {
	var buf bytes.Buffer
	_ = jpeg.Encode(&buf, m, &jpeg.Options{Quality: quality}) // into memory, and no taller than a JPEG may be
	return buf.Bytes()
}

// scanStart is where a JPEG's picture data begins: past its start-of-scan segment. One without has none.
func scanStart(raw []byte) int {
	for at := 2; at+4 <= len(raw); {
		size := int(binary.BigEndian.Uint16(raw[at+2:]))
		if raw[at+1] == 0xda {
			return at + 2 + size
		}
		at += 2 + size
	}
	return len(raw)
}

// cell is one part of the screen.
type cell struct {
	seq   uint32 // of the picture it last changed with
	with  *strip // its sharper tile's, while that is on its way
	level uint8  // how sharp the page has it, or is being sent it
	was   uint8  // the level before that
}

// strip is what one packet carries, without the packet's own head.
type strip struct {
	grid  *grid
	body  []byte
	cells []int  // of a sharper one: what it makes sharper
	seq   uint32 // the picture it is of
	frame bool   // part of a frame, or a sharper one
}

// grid is one device's screen, and what one page has of it.
type grid struct {
	now   *image.RGBA // padded to whole cells
	came  map[uint32]time.Time
	cells []cell
	queue []*strip // what of the newest frame has not gone yet
	size  image.Point
	cols  int
	rows  int
	at    int // where the next sharper strip goes on
	weigh [8]float64
	kept  map[uint32]*hist // frames that went, from the one the page shows on
	bands []int32          // of now, when made
	still time.Time        // when the screen last changed
	seq   uint32           // of the picture in now
	woke  uint32           // the first picture after the screen had rested
	sent  uint32           // of the newest frame that went, or goes
	shown uint32           // of the frame the page says it shows
	index uint8

	// of the newest frame, the parts that came over the stream: the frame is whole on the page once all of them did
	streamed map[uint16]bool
	// the last picture of the screen before this one (another size): no part of it goes again, its tiles are of the old screen
	since uint32

	media     float64 // when the device rendered the picture in now (media.go); 0: it did not say
	sentMedia float64 // that of the newest frame that went, or goes
	told      uint32  // the frame the page was told that of
}

var errNoPicture = errors.New("a picture this cannot read")

// show takes the device's next picture. fresh says it has another size than the last.
func (g *grid) show(body []byte, at time.Time) (fresh bool, err error) {
	about, err := jpeg.DecodeConfig(bytes.NewReader(body))
	if err != nil || about.Width < 1 || about.Height < 1 || about.Width > mostWide || about.Height > mostWide || about.Width*about.Height > mostPixels {
		return false, errNoPicture
	}
	m, err := jpeg.Decode(bytes.NewReader(body))
	if err != nil {
		return false, errNoPicture
	}
	size := m.Bounds().Size()
	fresh = g.now == nil || g.size != size
	cols, rows := (size.X+cellSize-1)/cellSize, (size.Y+cellSize-1)/cellSize
	next := image.NewRGBA(image.Rect(0, 0, cols*cellSize, rows*cellSize))
	draw.Draw(next, image.Rect(0, 0, size.X, size.Y), m, m.Bounds().Min, draw.Src)
	pad(next, size)
	if fresh {
		g.size, g.cols, g.rows, g.cells = size, cols, rows, make([]cell, cols*rows)
		g.at, g.sent, g.shown, g.queue, g.streamed, g.came = 0, g.seq, 0, nil, nil, map[uint32]time.Time{}
		g.since = g.seq
		g.kept = map[uint32]*hist{}
	}
	changed := false
	for i := range g.cells {
		if fresh || !sameCell(g.now, next, i%cols*cellSize, i/cols*cellSize) {
			g.cells[i].seq, g.cells[i].with, changed = g.seq+1, nil, true
		}
	}
	if changed {
		g.seq++
		if at.Sub(g.still) > restedFor {
			g.woke = g.seq
		}
		g.now, g.bands, g.still, g.came[g.seq] = next, nil, at, at
	}
	return fresh, nil
}

// pad goes on with the last column and row of m's size to its edge: a hard edge there would show in what is drawn inside it.
func pad(m *image.RGBA, size image.Point) {
	wide := m.Bounds().Dx() * 4
	for y := range size.Y {
		row := m.Pix[y*m.Stride : y*m.Stride+wide]
		for x := size.X * 4; x < wide; x += 4 {
			copy(row[x:x+4], row[size.X*4-4:size.X*4])
		}
	}
	for y := size.Y; y < m.Bounds().Dy(); y++ {
		copy(m.Pix[y*m.Stride:y*m.Stride+wide], m.Pix[(size.Y-1)*m.Stride:])
	}
}

func sameCell(a, b *image.RGBA, x, y int) bool {
	for row := y; row < y+cellSize; row++ {
		from := row*a.Stride + x*4
		if !bytes.Equal(a.Pix[from:from+cellSize*4], b.Pix[from:from+cellSize*4]) {
			return false
		}
	}
	return true
}

// shows takes the page's word for the frame it shows. It is only believed about frames that went: what it says wrong costs its
// own picture.
func (g *grid) shows(seq uint32) {
	if seq <= g.shown || seq > g.sent {
		return
	}
	g.shown = seq
	for s := range g.came {
		if s <= seq {
			delete(g.came, s)
		}
	}
	for s := range g.kept {
		if s < seq {
			delete(g.kept, s)
		}
	}
}

// behind is how old the page's picture is: since when the screen looks different. 0: it does not.
func (g *grid) behind(now time.Time) time.Duration {
	var most time.Duration
	for _, at := range g.came {
		most = max(most, now.Sub(at))
	}
	return most
}

// due: a frame at once, something sharper once the screen has rested a little.
func (g *grid) due(now time.Time) (urgency, time.Duration) {
	if len(g.queue) > 0 || g.sent < g.seq {
		return beside, 0
	}
	for i := range g.cells {
		if g.cells[i].level > 0 {
			return spare, max(0, restAfter-now.Sub(g.still))
		}
	}
	return spare, never
}

func (g *grid) take(r room) *parcel {
	if g.sent < g.seq && len(g.queue) == 0 {
		budget := max(r.budget, leastFrame)
		if g.wakes() { // it goes twice, and all of it should find room now
			budget = min(budget, max(leastFrame/2, float64(r.free*r.limit)*0.4))
		}
		g.frame(r.limit, budget)
	}
	var s *strip
	if len(g.queue) > 0 {
		s, g.queue = g.queue[0], g.queue[1:]
	} else if s = g.sharper(r.limit, r.budget); s == nil {
		return nil
	}
	return &parcel{of: s, body: s.body, twice: s.frame, both: s.frame && g.wakes()}
}

// wakes says the screen moves again and the page shows nothing of it yet.
func (g *grid) wakes() bool { return g.shown < g.woke }

// lost: a part of a frame goes again as long as no newer frame went, which needs nothing of it, and the page does not show it
// yet. A part of the screen before (another size) never goes again: its tiles are of the old screen. A sharper strip
// is made again.
func (g *grid) lost(p *parcel) {
	s, ok := p.of.(*strip)
	if !ok {
		return
	}
	if s.frame {
		if s.seq == g.sent && s.seq > g.shown && s.seq > g.since {
			g.queue = append(g.queue, s)
		}
		return
	}
	for _, i := range s.cells {
		if i < len(g.cells) && g.cells[i].with == s {
			g.cells[i].level, g.cells[i].with = g.cells[i].was, nil
		}
	}
}

// read says the page has the strip: it came over the stream. The newest frame is whole on the page once every part of it came
// so. A part that went over a connection beside the stream may never have come: when those connections end, the rest of the
// frame goes over the stream, and the page still lacks what went before. An older frame's part says nothing of the
// newest frame.
func (s *strip) read() {
	g := s.grid
	if !s.frame || s.seq != g.sent || g.streamed == nil {
		return
	}
	g.streamed[binary.BigEndian.Uint16(s.body[11:])] = true
	if len(g.streamed) == int(binary.BigEndian.Uint16(s.body[13:])) {
		g.shows(s.seq)
	}
}

func (g *grid) weight(level int) float64 {
	if g.weigh[level] == 0 {
		return float64(details()[level].quality) * 8
	}
	return g.weigh[level]
}

// frame cuts the screen as it is now into the strips of a new frame, in packets of limit bytes: the parts that changed since the
// frame the page shows. What only moved is taken from that frame; the rest goes as sharp as all of it fits budget bytes, and with
// what is left of them the parts that moved and are the least sharp.
func (g *grid) frame(limit int, budget float64) {
	if g.bands == nil {
		g.bands = bandsOf(g.now)
	}
	was, now := g.kept[g.shown], &hist{screen: g.now, bands: g.bands, level: make([]uint8, len(g.cells)), off: make([]float32, len(g.cells))}
	var changed []int
	for i := range g.cells {
		if g.cells[i].seq > g.shown {
			changed = append(changed, i)
		} else if was != nil {
			now.off[i] = was.off[i]
		}
	}
	moved := g.moves(was, now, changed)
	g.sent, g.sentMedia = g.seq, g.media
	for try := 0; ; try++ {
		level, keep := g.fit(len(changed)-len(moved), budget, moved)
		if g.cut(limit, budget, level, changed, keep, try == 3) {
			for i, m := range keep {
				now.off[i] = m.off
			}
			break
		}
	}
	for i, s := range g.queue {
		binary.BigEndian.PutUint16(s.body[11:], uint16(i))            //nolint:gosec // few strips
		binary.BigEndian.PutUint16(s.body[13:], uint16(len(g.queue))) //nolint:gosec // few strips
	}
	g.streamed = map[uint16]bool{}
	for i := range g.cells {
		now.level[i] = g.cells[i].level
	}
	if len(g.kept) < mostKept {
		g.kept[g.seq] = now
	}
}

// fit says how sharp anew cells can go in budget bytes, and which of those that moved stay so: the least sharp of them go
// anew too while there are bytes left.
func (g *grid) fit(anew int, budget float64, moved map[int]move) (level int, keep map[int]move) {
	all := details()
	one := func(level int) float64 { return g.weight(level) / float64(all[level].span*all[level].span) }
	for level < len(all)-1 && one(level)*float64(anew) > budget {
		level++
	}
	spare := int(budget/one(level)) - anew
	keep = maps.Clone(moved)
	for worst := len(all) - 1; worst > max(level, movedSharp) && spare > 0; worst-- {
		for i := range g.cells {
			if m, ok := keep[i]; ok && int(m.level) == worst && spare > 0 {
				delete(keep, i)
				spare--
			}
		}
	}
	return level, keep
}

// cut makes the strips of a frame. false: they are much more than budget bytes, and now the weight of the level is better known.
func (g *grid) cut(limit int, budget float64, level int, changed []int, moved map[int]move, last bool) bool {
	g.queue = nil
	anew := make([]bool, len(g.cells))
	for _, i := range changed {
		m, is := moved[i]
		if anew[i] = !is; is {
			g.cells[i].level, g.cells[i].with = m.level, nil
		}
	}
	if len(moved) > 0 {
		g.queue = append(g.queue, &strip{grid: g, seq: g.seq, frame: true, body: g.sayMoved(moved, g.shown)})
	}
	wanted := func(i int) bool { return anew[i] }
	tiles := g.pick(level, len(g.cells), 0, wanted)
	bytes := 0
	for at := 0; at < len(tiles); {
		n, scan := g.encode(tiles[at:], level, limit)
		g.queue = append(g.queue, &strip{grid: g, seq: g.seq, frame: true, body: g.write(tiles[at:at+n], level, g.shown, scan, wanted, func(c *cell) { c.level, c.with = uint8(level), nil })}) //nolint:gosec // eight levels
		at += n
		if bytes += len(scan) + tileHead*n; !last && float64(bytes) > 1.4*budget && level < len(details())-1 {
			g.weigh[level] = float64(bytes) / float64(at)
			return false
		}
	}
	return true
}

// sharper is one strip of sharper tiles for a screen that rests; nil when the page has, or is being sent, all of it sharp.
func (g *grid) sharper(limit int, budget float64) *strip {
	// as sharp as all of it can be soon: text that can be read now is worth more than a part of it as the device has it
	left := [firstSharp + 1]int{}
	for i := range g.cells {
		for level := range left {
			if int(g.cells[i].level) > level {
				left[level]++
			}
		}
	}
	level := 0
	for level < firstSharp && float64(left[level])*g.weight(level) > budget*sharpSoon.Seconds()/passTime.Seconds() {
		level++
	}
	for level > 0 && left[level] == 0 {
		level--
	}
	if left[level] == 0 {
		return nil
	}
	soft := func(i int) bool { return int(g.cells[i].level) > level }
	tiles := g.pick(level, max(1, int(float64(limit)/g.weight(level)*1.1)), g.at, soft)
	if len(tiles) == 0 {
		return nil
	}
	n, scan := g.encode(tiles, level, limit)
	s := &strip{grid: g, seq: g.seq}
	s.body = g.write(tiles[:n], level, g.sent, scan, soft, func(c *cell) { c.was, c.level, c.with = c.level, uint8(level), s }) //nolint:gosec // eight levels
	for _, t := range tiles[:n] {
		i := t.Y*g.cols + t.X
		s.cells = append(s.cells, i)
		if on := g.kept[g.sent]; on != nil {
			on.level[i], on.off[i] = uint8(level), 0 //nolint:gosec // eight levels
		}
	}
	g.at = (s.cells[n-1] + 1) % len(g.cells)
	return s
}

// pick names at most most tiles that hold cells the caller wants, from cell from on.
func (g *grid) pick(level, most, from int, wants func(int) bool) (tiles []image.Point) {
	span := details()[level].span
	seen := make(map[image.Point]bool, min(most, len(g.cells)))
	for step := 0; step < len(g.cells) && len(tiles) < most; step++ {
		i := (from + step) % len(g.cells)
		if !wants(i) {
			continue
		}
		if t := (image.Point{X: i % g.cols / span * span, Y: i / g.cols / span * span}); !seen[t] {
			seen[t] = true
			tiles = append(tiles, t)
		}
	}
	return tiles
}

// encode writes the first n of tiles as one picture, as many as a packet of limit bytes holds (one at least).
func (g *grid) encode(tiles []image.Point, level, limit int) (n int, scan []byte) {
	d := details()[level]
	n = min(len(tiles), mostTiles, max(1, int(float64(limit-packetHead-stripHead)/g.weight(level)*1.05)))
	full := false // a packet of more tiles than this was too large
	for {
		raw := encodeTiles(g.strip(tiles[:n], d.span), d.quality)
		scan = raw[len(d.head) : len(raw)-2]
		size := len(scan) + packetHead + stripHead + tileHead*n
		g.weigh[level] = max(1, g.weight(level)+(float64(len(scan))/float64(n)+tileHead-g.weight(level))*0.25)
		if more := min(len(tiles), mostTiles, n*limit*9/10/size); size <= limit && more > n+n/8 && !full { // a frame in fewer packets loses fewer
			n = more
			continue
		}
		if size <= limit || n == 1 {
			return n, scan
		}
		full = true
		n = max(1, min(n-1, n*limit*95/100/size))
	}
}

// write is a strip's bytes: its head, where each tile goes and which of its cells it is for, and the picture.
func (g *grid) write(tiles []image.Point, level int, base uint32, scan []byte, wants func(int) bool, sent func(*cell)) []byte {
	span := details()[level].span
	b := make([]byte, 0, stripHead+tileHead*len(tiles)+len(scan))
	b = append(b, g.index)
	b = binary.BigEndian.AppendUint32(b, g.seq)
	b = binary.BigEndian.AppendUint32(b, base)
	b = append(b, uint8(level), uint8(len(tiles)), 0, 0, 0, 0) //nolint:gosec // eight levels, mostTiles
	for _, t := range tiles {
		var mask uint16
		for dy := range span {
			for dx := range span {
				if t.X+dx >= g.cols || t.Y+dy >= g.rows {
					continue
				}
				if i := (t.Y+dy)*g.cols + t.X + dx; wants(i) {
					mask |= 1 << (dy*span + dx)
					sent(&g.cells[i])
				}
			}
		}
		b = append(b, uint8(t.X), uint8(t.Y)) //nolint:gosec // mostWide
		b = binary.BigEndian.AppendUint16(b, mask)
	}
	return append(b, scan...)
}

// strip is tiles under each other, as one picture.
func (g *grid) strip(tiles []image.Point, span int) *image.RGBA {
	m := image.NewRGBA(image.Rect(0, 0, cellSize, cellSize*len(tiles)))
	for i, t := range tiles {
		to := image.Rect(0, i*cellSize, cellSize, (i+1)*cellSize)
		in := image.Rect(t.X*cellSize, t.Y*cellSize, (t.X+span)*cellSize, (t.Y+span)*cellSize).Intersect(g.now.Bounds())
		if span == 1 {
			draw.Draw(m, to, g.now, in.Min, draw.Src)
			continue
		}
		shrink(m, to.Min, g.now, in, span)
	}
	return m
}

// shrink draws in of from at to, span times smaller each way: every pixel is the mean of the span by span it stands for. A tile
// at the screen's edge stands for cells past it: the rest of it goes on with its last column and row, as pad does, since black
// there would bleed into the cells the page draws from it.
func shrink(m *image.RGBA, to image.Point, from *image.RGBA, in image.Rectangle, span int) {
	wide, high := in.Dx()/span, in.Dy()/span
	if wide == 0 || high == 0 {
		return
	}
	for y := range high {
		out := m.Pix[m.PixOffset(to.X, to.Y+y):]
		for x := range wide {
			var sum [3]int
			for dy := range span {
				row := from.Pix[from.PixOffset(in.Min.X+x*span, in.Min.Y+y*span+dy):]
				for dx := range span {
					for c := range sum {
						sum[c] += int(row[dx*4+c])
					}
				}
			}
			for c, v := range sum {
				out[x*4+c] = uint8(v / (span * span)) //nolint:gosec // a mean of bytes
			}
			out[x*4+3] = 255
		}
	}
	for y := range cellSize {
		out := m.Pix[m.PixOffset(to.X, to.Y+y):]
		last := m.Pix[m.PixOffset(to.X, to.Y+min(y, high-1)):]
		for x := range cellSize {
			if x >= wide || y >= high {
				copy(out[x*4:x*4+4], last[min(x, wide-1)*4:])
			}
		}
	}
}
