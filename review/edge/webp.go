package main

import (
	"encoding/binary"
	"image"
	"sort"
)

// webpLossless writes an image's exact pixels as a lossless WebP (VP8L, RFC 9649), which every browser and the page's
// CanvasKit decode. The scene's PNGs come from the core at its fastest zlib level, and a screen's bitmaps repeat a lot (flat
// fills, the row above, one colour again): lossless WebP's backward references, colour cache and predictors find that where
// PNG's filters and deflate do not. The edge keeps no dependencies, so the encoder is here, and only the parts of VP8L it
// needs: the subtract-green and predictor transforms, a colour cache, LZ77 backward references and one set of prefix codes.
//
// It returns nil for what it does not write: a side past VP8L's 16384, more than webpPixels pixels, or pixels that are not
// 8-bit straight RGBA (an *image.NRGBA, or an opaque *image.RGBA: what Go's PNG decoder gives for the core's PNGs).
const (
	webpPixels    = 4 << 20 // ~24 bytes a pixel while it works (pixels, hash chain, tokens): ~100 MB, on at most `reducers` images
	webpSide      = 1 << 14
	webpCacheBits = 10
	webpPredBits  = 4    // predictor blocks of 16 x 16 pixels
	webpMaxLen    = 4096 // VP8L's longest backward reference
	webpWindow    = 1<<20 - 120
	webpHashBits  = 16
	webpChain     = 24 // hash-chain candidates looked at a pixel
)

// argbOf: the image's pixels as VP8L's ARGB words, or nil.
func argbOf(m image.Image) []uint32 {
	b := m.Bounds()
	w, h := b.Dx(), b.Dy()
	if w <= 0 || h <= 0 || w > webpSide || h > webpSide || w*h > webpPixels {
		return nil
	}
	out := make([]uint32, 0, w*h)
	switch src := m.(type) {
	case *image.NRGBA:
		for y := range h {
			row := src.Pix[(y+b.Min.Y-src.Rect.Min.Y)*src.Stride+(b.Min.X-src.Rect.Min.X)*4:]
			for x := range w {
				p := row[4*x : 4*x+4 : 4*x+4]
				out = append(out, uint32(p[3])<<24|uint32(p[0])<<16|uint32(p[1])<<8|uint32(p[2]))
			}
		}
	case *image.RGBA:
		for y := range h {
			row := src.Pix[(y+b.Min.Y-src.Rect.Min.Y)*src.Stride+(b.Min.X-src.Rect.Min.X)*4:]
			for x := range w {
				p := row[4*x : 4*x+4 : 4*x+4]
				if p[3] != 255 {
					return nil // premultiplied: straight values are not exact
				}
				out = append(out, 0xff000000|uint32(p[0])<<16|uint32(p[1])<<8|uint32(p[2]))
			}
		}
	default:
		return nil
	}
	return out
}

func webpLossless(m image.Image) []byte {
	argb := argbOf(m)
	if argb == nil {
		return nil
	}
	w, h := m.Bounds().Dx(), m.Bounds().Dy()
	alpha := uint32(0)
	for _, p := range argb {
		if p>>24 != 0xff {
			alpha = 1
			break
		}
	}
	var bw bitWriter
	bw.put(0x2f, 8)
	bw.put(uint32(w-1), 14) //nolint:gosec // 1..16384
	bw.put(uint32(h-1), 14) //nolint:gosec // 1..16384
	bw.put(alpha, 1)
	bw.put(0, 3)
	// subtract green, then the predictor: the decoder undoes them in the other order
	for i, p := range argb {
		g := p >> 8 & 0xff
		argb[i] = p&0xff00ff00 | ((p>>16&0xff)-g)&0xff<<16 | ((p&0xff)-g)&0xff
	}
	bw.put(1, 1)
	bw.put(2, 2)
	modes, tw := choosePredictors(argb, w, h)
	predict(argb, w, h, modes, tw)
	bw.put(1, 1)
	bw.put(0, 2)
	bw.put(webpPredBits-2, 3)
	sub := make([]uint32, len(modes))
	for i, md := range modes {
		sub[i] = 0xff000000 | uint32(md)<<8
	}
	writeImage(&bw, sub, tw, 0, false)
	bw.put(0, 1) // no more transforms
	writeImage(&bw, argb, w, webpCacheBits, true)
	data := bw.bytes()
	pad := len(data) & 1
	out := make([]byte, 0, 20+len(data)+pad)
	out = append(out, "RIFF"...)
	out = binary.LittleEndian.AppendUint32(out, uint32(12+len(data)+pad)) //nolint:gosec // at most a few hundred MB
	out = append(out, "WEBPVP8L"...)
	out = binary.LittleEndian.AppendUint32(out, uint32(len(data))) //nolint:gosec // as above
	out = append(out, data...)
	if pad == 1 {
		out = append(out, 0)
	}
	return out
}

type bitWriter struct {
	buf []byte
	acc uint64
	n   uint
}

// put writes v's low n bits (n <= 32), least significant first.
func (b *bitWriter) put(v uint32, n uint) {
	b.acc |= uint64(v&(1<<n-1)) << b.n
	b.n += n
	for b.n >= 8 {
		b.buf = append(b.buf, byte(b.acc))
		b.acc >>= 8
		b.n -= 8
	}
}

func (b *bitWriter) bytes() []byte {
	if b.n > 0 {
		b.buf = append(b.buf, byte(b.acc))
		b.acc, b.n = 0, 0
	}
	return b.buf
}

// --- predictors (RFC 9649 4.1) ---

func avg2(a, b uint32) uint32 { return ((a^b)&0xfefefefe)>>1 + a&b }

func clamp255(v int32) uint32 {
	if v < 0 {
		return 0
	}
	if v > 255 {
		return 255
	}
	return uint32(v)
}

func ch(p uint32, s uint) int32 { return int32(p >> s & 0xff) } //nolint:gosec // a byte

func addSubFull(a, b, c uint32) uint32 {
	var o uint32
	for s := uint(0); s < 32; s += 8 {
		o |= clamp255(ch(a, s)+ch(b, s)-ch(c, s)) << s
	}
	return o
}

func addSubHalf(a, b uint32) uint32 {
	var o uint32
	for s := uint(0); s < 32; s += 8 {
		x := ch(a, s)
		o |= clamp255(x+(x-ch(b, s))/2) << s
	}
	return o
}

func abs32(v int32) int32 {
	if v < 0 {
		return -v
	}
	return v
}

func selectPred(l, t, tl uint32) uint32 {
	var pl, pt int32
	for s := uint(0); s < 32; s += 8 {
		p := ch(l, s) + ch(t, s) - ch(tl, s)
		pl += abs32(p - ch(l, s))
		pt += abs32(p - ch(t, s))
	}
	if pl < pt {
		return l
	}
	return t
}

// pred: pixel i's prediction by mode md, for a pixel not on the first row or column. TR of the last column is the first
// pixel of the current row, which is where i - w + 1 lands.
func pred(px []uint32, i, w int, md byte) uint32 {
	l, t, tl, tr := px[i-1], px[i-w], px[i-w-1], px[i-w+1]
	switch md {
	case 0:
		return 0xff000000
	case 1:
		return l
	case 2:
		return t
	case 3:
		return tr
	case 4:
		return tl
	case 5:
		return avg2(avg2(l, tr), t)
	case 6:
		return avg2(l, tl)
	case 7:
		return avg2(l, t)
	case 8:
		return avg2(tl, t)
	case 9:
		return avg2(t, tr)
	case 10:
		return avg2(avg2(l, tl), avg2(t, tr))
	case 11:
		return selectPred(l, t, tl)
	case 12:
		return addSubFull(l, t, tl)
	default:
		return addSubHalf(avg2(l, t), tl)
	}
}

// sub: per channel p - q, mod 256
func sub(p, q uint32) uint32 {
	ag := (p | 0x00ff00ff) - (q & 0xff00ff00)
	rb := (p | 0xff00ff00) - (q & 0x00ff00ff)
	return ag&0xff00ff00 | rb&0x00ff00ff
}

// cost of a residual: the sum of its channels' distance from 0, as signed bytes
func cost(r uint32) int32 {
	var c int32
	for s := uint(0); s < 32; s += 8 {
		c += abs32(int32(int8(r >> s))) //nolint:gosec // the channel as a signed byte, on purpose
	}
	return c
}

// choosePredictors picks, for each block, the mode with the smallest residuals inside it.
func choosePredictors(px []uint32, w, h int) ([]byte, int) {
	bs := 1 << webpPredBits
	tw, th := (w+bs-1)/bs, (h+bs-1)/bs
	modes := make([]byte, tw*th)
	for ty := range th {
		for tx := range tw {
			best, bestCost := byte(11), int64(-1)
			for md := byte(0); md < 14; md++ {
				var c int64
				for y := max(ty*bs, 1); y < min((ty+1)*bs, h) && (bestCost < 0 || c < bestCost); y += 2 { // every other row and
					for x := max(tx*bs, 1); x < min((tx+1)*bs, w); x += 2 { // column: a quarter of the work, as good a choice
						i := y*w + x
						c += int64(cost(sub(px[i], pred(px, i, w, md))))
					}
				}
				if bestCost < 0 || c < bestCost {
					best, bestCost = md, c
				}
			}
			modes[ty*tw+tx] = best
		}
	}
	return modes, tw
}

// predict replaces each pixel by its residual, last pixel first: a prediction reads only pixels before it, still whole.
func predict(px []uint32, w, h int, modes []byte, tw int) {
	for y := h - 1; y >= 0; y-- {
		for x := w - 1; x >= 0; x-- {
			i := y*w + x
			var p uint32
			switch {
			case i == 0:
				p = 0xff000000
			case y == 0:
				p = px[i-1]
			case x == 0:
				p = px[i-w]
			default:
				p = pred(px, i, w, modes[(y>>webpPredBits)*tw+x>>webpPredBits])
			}
			px[i] = sub(px[i], p)
		}
	}
}

// --- entropy-coded image (RFC 9649 5) ---

// a token: a literal pixel, a colour-cache index, or a backward reference
type wtoken struct { // 12 bytes: the encoder's largest buffer is one of these a pixel, at worst
	px   uint32
	d    uint32 // copy distance code: at most webpWindow + 120
	n    uint16 // copy length (at most webpMaxLen), or cache index
	kind byte   // 0 literal, 1 cache, 2 copy
}

func cacheIndex(p uint32, bits uint) int { return int((0x1e35a7bd * p) >> (32 - bits)) }

// prefixOf: VP8L's prefix coding of a length or distance code v >= 1: the prefix symbol, its extra bits and their value.
func prefixOf(v int) (sym int, nbits uint, extra uint32) {
	d := v - 1
	if d < 4 {
		return d, 0, 0
	}
	hb := 31
	for d>>hb == 0 {
		hb--
	}
	second := d >> (hb - 1) & 1
	nbits = uint(hb - 1)                                    //nolint:gosec // hb >= 2
	return 2*hb + second, nbits, uint32(d) & (1<<nbits - 1) //nolint:gosec // 0 <= d < 1 << 21
}

// distCode: a backward reference's distance as VP8L codes it. Codes 1 and 2 are the pixel above and the one to the left
// (the first two of the spec's 120 short codes); any other distance d is d + 120.
func distCode(dist, w int) int {
	switch dist {
	case w:
		return 1
	case 1:
		return 2
	}
	return dist + 120
}

func tokenize(px []uint32, w int, cacheBits uint) []wtoken {
	n := len(px)
	toks := make([]wtoken, 0, n/2)
	var cache []uint32
	if cacheBits > 0 {
		cache = make([]uint32, 1<<cacheBits)
	}
	put := func(p uint32) {
		if cache != nil {
			cache[cacheIndex(p, cacheBits)] = p
		}
	}
	head, prev := make([]int32, 1<<webpHashBits), make([]int32, n)
	for i := range head {
		head[i] = -1
	}
	hashAt := func(i int) uint32 { return (px[i]*0x1e35a7bd ^ px[i+1]*0x9e3779b1) >> (32 - webpHashBits) }
	insert := func(i int) {
		if i+1 < n {
			hv := hashAt(i)
			prev[i] = head[hv]
			head[hv] = int32(i) //nolint:gosec // < webpPixels
		}
	}
	match := func(i, j int) int {
		m, lim := 0, min(webpMaxLen, n-i)
		for m < lim && px[i+m] == px[j+m] {
			m++
		}
		return m
	}
	for i := 0; i < n; {
		bestLen, bestDist := 0, 0
		if i+1 < n {
			try := func(j int) {
				if j < 0 || i-j > webpWindow {
					return
				}
				if m := match(i, j); m > bestLen || m == bestLen && m > 0 && distCode(i-j, w) < distCode(bestDist, w) {
					bestLen, bestDist = m, i-j
				}
			}
			try(i - 1)
			if i >= w {
				try(i - w)
			}
			j := int(head[hashAt(i)])
			for k := 0; k < webpChain && j >= 0 && i-j <= webpWindow; k++ {
				try(j)
				j = int(prev[j])
			}
		}
		if bestLen >= 3 {
			toks = append(toks, wtoken{kind: 2, n: uint16(bestLen), d: uint32(distCode(bestDist, w))}) //nolint:gosec // bounded above
			for k := range bestLen {
				put(px[i+k])
				insert(i + k)
			}
			i += bestLen
			continue
		}
		p := px[i]
		if len(cache) > 0 && cache[cacheIndex(p, cacheBits)] == p {
			toks = append(toks, wtoken{kind: 1, n: uint16(cacheIndex(p, cacheBits))}) //nolint:gosec // < 1 << webpCacheBits
		} else {
			toks = append(toks, wtoken{kind: 0, px: p})
		}
		put(p)
		insert(i)
		i++
	}
	return toks
}

// writeImage: an entropy-coded image of px, w wide. main: the image's own pixels (it says whether there are meta prefix
// codes); a transform's sub-image does not.
func writeImage(bw *bitWriter, px []uint32, w int, cacheBits uint, main bool) {
	toks := tokenize(px, w, cacheBits)
	green := 256 + 24
	if cacheBits > 0 {
		green += 1 << cacheBits
	}
	counts := [5][]uint32{make([]uint32, green), make([]uint32, 256), make([]uint32, 256), make([]uint32, 256), make([]uint32, 40)}
	for _, t := range toks {
		switch t.kind {
		case 0:
			counts[0][t.px>>8&0xff]++
			counts[1][t.px>>16&0xff]++
			counts[2][t.px&0xff]++
			counts[3][t.px>>24]++
		case 1:
			counts[0][280+int(t.n)]++
		default:
			s, _, _ := prefixOf(int(t.n))
			counts[0][256+s]++
			ds, _, _ := prefixOf(int(t.d))
			counts[4][ds]++
		}
	}
	if cacheBits > 0 {
		bw.put(1, 1)
		bw.put(uint32(cacheBits), 4)
	} else {
		bw.put(0, 1)
	}
	if main {
		bw.put(0, 1) // one set of prefix codes for the whole image
	}
	var codes [5]prefixCode
	for k := range codes {
		codes[k] = writeCode(bw, counts[k])
	}
	for _, t := range toks {
		switch t.kind {
		case 0:
			codes[0].emit(bw, int(t.px>>8&0xff))
			codes[1].emit(bw, int(t.px>>16&0xff))
			codes[2].emit(bw, int(t.px&0xff))
			codes[3].emit(bw, int(t.px>>24))
		case 1:
			codes[0].emit(bw, 280+int(t.n))
		default:
			s, nb, ex := prefixOf(int(t.n))
			codes[0].emit(bw, 256+s)
			bw.put(ex, nb)
			ds, nb, ex := prefixOf(int(t.d))
			codes[4].emit(bw, ds)
			bw.put(ex, nb)
		}
	}
}

// --- prefix codes ---

type prefixCode struct {
	lens  []uint8 // 0 for every symbol when the code has one symbol: it is read in no bits
	codes []uint16
}

func (c *prefixCode) emit(bw *bitWriter, s int) {
	if c.lens[s] > 0 {
		bw.put(uint32(c.codes[s]), uint(c.lens[s]))
	}
}

// huffLengths: code lengths no longer than limit for the counts (0 for a count of 0); every used symbol gets at least 1.
// Raising the floor evens the weights: past the largest count the code is balanced, and fits any alphabet of at most
// 1 << limit symbols, which every caller's is (1304 symbols at 15, 19 at 7). The floor stops there whatever happens.
func huffLengths(counts []uint32, limit int) []uint8 {
	lens := make([]uint8, len(counts))
	type node struct {
		w           uint64
		left, right int // children's node index, -1 for a leaf
		sym         int
	}
	for floor := uint64(1); ; floor *= 2 {
		last := floor > 1<<32
		var nodes []node
		for s, c := range counts {
			if c > 0 {
				nodes = append(nodes, node{w: max(uint64(c), floor), left: -1, right: -1, sym: s})
			}
		}
		if len(nodes) == 0 {
			return lens
		}
		if len(nodes) == 1 {
			lens[nodes[0].sym] = 1
			return lens
		}
		sort.SliceStable(nodes, func(a, b int) bool { return nodes[a].w < nodes[b].w })
		leaves := len(nodes)
		// two queues: leaves in order, then the internal nodes as they are made (also in order)
		li, qi := 0, leaves
		pick := func() int {
			if li < leaves && (qi >= len(nodes) || nodes[li].w <= nodes[qi].w) {
				li++
				return li - 1
			}
			qi++
			return qi - 1
		}
		for len(nodes) < 2*leaves-1 {
			a, b := pick(), pick()
			nodes = append(nodes, node{w: nodes[a].w + nodes[b].w, left: a, right: b, sym: -1})
		}
		depth := make([]int, len(nodes))
		deepest := 0
		for i := len(nodes) - 1; i >= 0; i-- {
			if nodes[i].left >= 0 {
				depth[nodes[i].left], depth[nodes[i].right] = depth[i]+1, depth[i]+1
			} else {
				deepest = max(deepest, depth[i])
			}
		}
		if deepest > limit && !last {
			continue
		}
		for i := range leaves {
			lens[nodes[i].sym] = uint8(depth[i]) //nolint:gosec // <= limit
		}
		return lens
	}
}

// canonical codes, bit-reversed for a least-significant-first reader
func canonical(lens []uint8) []uint16 {
	var count [17]int
	for _, l := range lens {
		count[l]++
	}
	count[0] = 0
	var next [17]int
	code := 0
	for l := 1; l <= 16; l++ {
		code = (code + count[l-1]) << 1
		next[l] = code
	}
	codes := make([]uint16, len(lens))
	for s, l := range lens {
		if l == 0 {
			continue
		}
		c := next[l]
		next[l]++
		r := 0
		for k := 0; k < int(l); k++ {
			r = r<<1 | c>>k&1
		}
		codes[s] = uint16(r) //nolint:gosec // < 1 << 15
	}
	return codes
}

var codeLengthOrder = [19]int{17, 18, 0, 1, 2, 3, 4, 5, 16, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15}

// writeCode writes a prefix code for counts and returns it.
func writeCode(bw *bitWriter, counts []uint32) prefixCode {
	var used []int
	for s, c := range counts {
		if c > 0 {
			used = append(used, s)
		}
	}
	lens := make([]uint8, len(counts))
	if len(used) == 0 {
		used = []int{0}
	}
	if len(used) <= 2 && used[len(used)-1] < 256 {
		bw.put(1, 1)                   // simple code
		bw.put(uint32(len(used)-1), 1) //nolint:gosec // 0 or 1
		if used[0] < 2 {
			bw.put(0, 1)
			bw.put(uint32(used[0]), 1) //nolint:gosec // 0 or 1
		} else {
			bw.put(1, 1)
			bw.put(uint32(used[0]), 8) //nolint:gosec // < 256
		}
		if len(used) == 2 {
			bw.put(uint32(used[1]), 8) //nolint:gosec // < 256
			lens[used[0]], lens[used[1]] = 1, 1
		}
		return prefixCode{lens: lens, codes: canonical(lens)}
	}
	lens = huffLengths(counts, 15)
	bw.put(0, 1) // normal code
	// the lengths, run-length coded: 16 repeats the previous length 3-6 times, 17 and 18 a zero 3-10 and 11-138 times
	type rl struct {
		sym   int
		nbits uint
		extra uint32
	}
	var runs []rl
	for i := 0; i < len(lens); {
		l, j := lens[i], i
		for j < len(lens) && lens[j] == l {
			j++
		}
		n := j - i
		if l == 0 {
			for n > 0 {
				switch {
				case n >= 11:
					k := min(n, 138)
					runs = append(runs, rl{18, 7, uint32(k - 11)}) //nolint:gosec // < 128
					n -= k
				case n >= 3:
					runs = append(runs, rl{17, 3, uint32(n - 3)}) //nolint:gosec // < 8
					n = 0
				default:
					runs = append(runs, rl{0, 0, 0})
					n--
				}
			}
		} else {
			runs = append(runs, rl{int(l), 0, 0})
			n--
			for n > 0 {
				if n >= 3 {
					k := min(n, 6)
					runs = append(runs, rl{16, 2, uint32(k - 3)}) //nolint:gosec // < 4
					n -= k
				} else {
					runs = append(runs, rl{int(l), 0, 0})
					n--
				}
			}
		}
		i = j
	}
	var cc [19]uint32
	for _, r := range runs {
		cc[r.sym]++
	}
	clens := huffLengths(cc[:], 7)
	num := 4
	for k := range codeLengthOrder {
		if clens[codeLengthOrder[k]] > 0 {
			num = max(num, k+1)
		}
	}
	bw.put(uint32(num-4), 4) //nolint:gosec // 0..15
	for k := range num {
		bw.put(uint32(clens[codeLengthOrder[k]]), 3)
	}
	bw.put(0, 1) // every symbol's length follows
	cl := prefixCode{lens: clens, codes: canonical(clens)}
	single := func(ls []uint8) bool {
		n := 0
		for _, l := range ls {
			if l > 0 {
				n++
			}
		}
		return n == 1
	}
	if single(clens) {
		cl.lens = make([]uint8, len(clens))
	}
	for _, r := range runs {
		cl.emit(bw, r.sym)
		bw.put(r.extra, r.nbits)
	}
	out := prefixCode{lens: lens, codes: canonical(lens)}
	if single(lens) {
		out.lens = make([]uint8, len(lens))
	}
	return out
}
