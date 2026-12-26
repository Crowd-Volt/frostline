package inputverbs

import (
	"fmt"
	"image"
	"image/color"
	"image/png"
	"math"
	"slices"
	"sync"

	"frostline/domain/fls1"
)

// A reader of form 2 gets a message before the images it names (Scene). Making a PNG takes 2.5 ms of a small image and a tenth
// of a second of a screen's, and a list that scrolls brings two dozen new ones at once: written ahead of the message that names
// them they held it back for 48 ms, and every message after it, which only moves the list, as well (MEASURED 12-22). A page can
// wait for a picture in one row; it cannot guess where the list is. So the pictures are made beside the messages and written
// as they come, the smallest of them first: a photo of ten million bytes takes a third of a second, and the icons that came
// behind it left as many holes for as long (MEASURED 12-25).
//
// The app chooses its pictures and the caller how fast it takes them, so what a session holds of them is bounded: the pixels that
// wait for the message that names them (holdMostBytes), those that wait to be made or are being made and the PNGs on their way
// (pictureMostBytes), and the PNGs kept (keptMostBytes). Past a bound the next message waits, and with it the tap: what does not fit
// comes later. With the one that waits outside and the PNG being made these are 120 MB. Of pictures of 16 MB of noise a session held 98,
// and the heap had 159 with what was not collected yet (MEASURED 12-25).
const (
	pictureMakers    = 2         // PNGs made at once
	pictureLarge     = 4 << 20   // of images with more pixel bytes one is made at a time: its PNG can be as large as it is
	pictureSmall     = 256 << 10 // one more maker takes only images of so many pixel bytes, so they do not wait for two photos
	picturePassed    = 64        // an image that so many were taken before is the next
	pictureMostBytes = 24 << 20  // bytes waiting to be made, being made and on their way; past it the next message waits for them
	pictureLeast     = 4 << 10   // what an image counts for at least in each of the bounds: beside its bytes it costs a few hundred to keep
	pictureMostPNG   = 16 << 20  // a PNG of more is made again at half the size: a relay frames no more in one (live.py MAX_FRAME)
)

// pictureCost is what an image of n bytes counts for: by its bytes alone six million of one pixel fitted into pictureMostBytes, each with a
// name and a place in the row that next goes through.
func pictureCost(n int) int { return max(n, pictureLeast) }

// pictures makes and writes a session's images beside its messages. write is called from its own goroutines.
type pictures struct {
	write   func(h fls1.Hash, png *keptPNG) error
	room    *sync.Cond
	err     error // the first one: the session ends with it
	todo    []fls1.RawImage
	mu      sync.Mutex
	done    sync.WaitGroup
	bytes   int
	passed  int  // how many were taken before the one that has waited longest
	large   bool // one of more than pictureLarge is being made
	stopped bool
}

func newPictures(write func(h fls1.Hash, png *keptPNG) error) *pictures {
	p := &pictures{write: write}
	p.room = sync.NewCond(&p.mu)
	for range pictureMakers {
		p.done.Add(1)
		go p.make(math.MaxInt)
	}
	p.done.Add(1)
	go p.make(pictureSmall)
	return p
}

// add takes images to make. It waits for each until it fits into pictureMostBytes, and returns the error that ended the makers.
func (p *pictures) add(ms []fls1.RawImage) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, m := range ms {
		for p.bytes > 0 && p.bytes+pictureCost(len(m.Pixels)) > pictureMostBytes && !p.stopped {
			p.room.Wait()
		}
		if p.stopped {
			break
		}
		p.todo, p.bytes = append(p.todo, m), p.bytes+pictureCost(len(m.Pixels))
		p.room.Broadcast() // before it waits itself
	}
	return p.err
}

// next takes the image to make now, of at most so many pixel bytes: the smallest, or the oldest once enough were taken before it. A large
// one waits while another is made.
func (p *pictures) next(most int) (fls1.RawImage, bool) {
	if p.large {
		most = min(most, pictureLarge)
	}
	at := -1
	for i := range p.todo {
		if n := len(p.todo[i].Pixels); n <= most && (at < 0 || n < len(p.todo[at].Pixels)) {
			at = i
		}
		if at == 0 && p.passed >= picturePassed {
			break
		}
	}
	if at < 0 {
		return fls1.RawImage{}, false
	}
	m := p.todo[at]
	p.large = p.large || len(m.Pixels) > pictureLarge
	p.passed++
	if at == 0 {
		p.passed = 0
	}
	p.todo = slices.Delete(p.todo, at, at+1)
	return m, true
}

func (p *pictures) make(most int) {
	defer p.done.Done()
	for {
		p.mu.Lock()
		m, ok := p.next(most)
		for !ok && !p.stopped {
			p.room.Wait()
			m, ok = p.next(most)
		}
		if p.stopped {
			p.mu.Unlock()
			return
		}
		p.mu.Unlock()
		hash, n := m.Hash, len(m.Pixels)
		png, err := scenePNG(m)
		m = fls1.RawImage{} // the PNG alone is held while the caller takes it
		p.mu.Lock()
		p.bytes += png.size - pictureCost(n)
		p.large = p.large && n <= pictureLarge
		p.room.Broadcast()
		p.mu.Unlock()
		if err == nil {
			err = p.write(hash, png)
		}
		p.mu.Lock()
		p.bytes -= png.size
		if err != nil && p.err == nil {
			p.err, p.stopped = err, true
		}
		p.room.Broadcast()
		p.mu.Unlock()
	}
}

// finish waits until every image is written: the tests' end of a feed.
func (p *pictures) finish() error {
	p.mu.Lock()
	defer p.mu.Unlock()
	for p.bytes > 0 && !p.stopped {
		p.room.Wait()
	}
	return p.err
}

// stop ends the makers; what still waits is not written.
func (p *pictures) stop() {
	p.halt()
	p.done.Wait()
}

// halt says that nothing more is made, and waits for nobody.
func (p *pictures) halt() {
	p.mu.Lock()
	p.stopped = true
	p.room.Broadcast()
	p.mu.Unlock()
}

// kept holds the PNGs written last, up to keptMostBytes, so that a scene that shows an image again after a checkpoint dropped it
// gets it from here and does not have to start over for it.
type kept struct {
	pngs  map[fls1.Hash]*keptPNG
	order []fls1.Hash // oldest first
	bytes int
	most  int // keptMostBytes (tests lower it)
}

// keptPNG is an image's PNG in blocks of sceneImagePart, the parts form 2 sends it in: in one piece it would be copied each time it grows,
// and the PNG of a photo is half as large as the photo.
type keptPNG struct {
	blocks [][]byte
	size   int
	w, h   uint64
	format uint8
}

const keptMostBytes = 32 << 20

// Write takes the PNG's next bytes.
func (p *keptPNG) Write(b []byte) (int, error) {
	n := len(b)
	for len(b) > 0 {
		k := len(p.blocks) - 1
		if k < 0 || len(p.blocks[k]) == sceneImagePart {
			block := []byte{} // the first grows as it needs: an icon's PNG is a few hundred bytes
			if k >= 0 {
				block = make([]byte, 0, sceneImagePart)
			}
			p.blocks = append(p.blocks, block)
			k++
		}
		fits := min(len(b), sceneImagePart-len(p.blocks[k]))
		p.blocks[k] = append(p.blocks[k], b[:fits]...)
		b = b[fits:]
	}
	p.size += n
	return n, nil
}

func (p *keptPNG) head(h fls1.Hash) *sceneRecord {
	return &sceneRecord{Img: h.String(), Format: &p.format, W: p.w, H: p.h, Type: "image/png"}
}

func (k *kept) put(h fls1.Hash, p *keptPNG) {
	if _, ok := k.pngs[h]; ok || p.size > k.most {
		return
	}
	if k.pngs == nil {
		k.pngs = map[fls1.Hash]*keptPNG{}
	}
	k.pngs[h] = p
	k.order = append(k.order, h)
	k.bytes += pictureCost(p.size)
	for k.bytes > k.most {
		old := k.order[0]
		k.order = k.order[1:]
		if gone := k.pngs[old]; gone != nil {
			k.bytes -= pictureCost(gone.size)
		}
		delete(k.pngs, old)
	}
}

// scenePNG is a canonical image as FLS1 section 6's PNG: RGBA8 premultiplied becomes straight RGBA, an A8 coverage mask
// becomes white with the coverage as alpha. It is made in the image's own pixels, which are not to be used afterwards: a copy of the
// largest mask a frame holds would be 64 MB. One of more than pictureMostPNG is made again at half the size, with a w and h that say so.
func scenePNG(m fls1.RawImage) (*keptPNG, error) {
	w, h := int(m.W), int(m.H) //nolint:gosec // <= ImageSide (decoded)
	each := 1
	switch m.Format {
	case fls1.FormatRGBA8:
		each = 4
	case fls1.FormatA8:
	default:
		return &keptPNG{}, fmt.Errorf("%w: image format %d is not sent in v1", fls1.ErrEnum, m.Format)
	}
	if len(m.Pixels) != w*h*each {
		return &keptPNG{}, fmt.Errorf("%w: an image of %d x %d with %d bytes", fls1.ErrShape, w, h, len(m.Pixels))
	}
	if each == 4 {
		for i := 0; i+3 < len(m.Pixels); i += 4 {
			if p := m.Pixels[i : i+4 : i+4]; p[3] != 0 && p[3] != 255 {
				p[0], p[1], p[2] = unpremultiply(p[0], p[3]), unpremultiply(p[1], p[3]), unpremultiply(p[2], p[3])
			}
		}
	}
	for px := m.Pixels; ; px, w, h = halved(px, w, h, each), (w+1)/2, (h+1)/2 {
		var img image.Image = &image.NRGBA{Pix: px, Stride: 4 * w, Rect: image.Rect(0, 0, w, h)}
		if each == 1 {
			img = &whiteMask{coverage: px, w: w, h: h}
		}
		out := &keptPNG{w: uint64(w), h: uint64(h), format: m.Format} //nolint:gosec // at most the image's
		enc := png.Encoder{CompressionLevel: png.BestSpeed}
		if err := enc.Encode(out, img); err != nil {
			return &keptPNG{}, fmt.Errorf("encode an image: %w", err)
		}
		if out.size <= pictureMostPNG {
			return out, nil
		}
	}
}

// halved is a picture at half the size, in the same bytes: each pixel the mean of the four, or fewer at an odd edge, that it
// stands for, their colours by their alpha.
func halved(px []byte, w, h, each int) []byte {
	to := 0
	for y := 0; y < h; y += 2 {
		for x := 0; x < w; x += 2 {
			var sum [4]int
			n := 0
			for v := y; v < min(y+2, h); v++ {
				for u := x; u < min(x+2, w); u++ {
					p := px[(v*w+u)*each:][:each]
					a := int(p[each-1])
					for i := range each - 1 {
						sum[i] += int(p[i]) * a
					}
					sum[3] += a
					n++
				}
			}
			for i := range each - 1 {
				px[to+i] = byte((sum[i] + sum[3]/2) / max(sum[3], 1)) //nolint:gosec // a mean of bytes
			}
			px[to+each-1] = byte((sum[3] + n/2) / n) //nolint:gosec // a mean of bytes
			to += each
		}
	}
	return px[:to]
}

// whiteMask is an A8 coverage as the picture its PNG is, white with the coverage as alpha, without the four bytes a pixel of one.
type whiteMask struct {
	coverage []byte
	w, h     int
}

// whites is white with each alpha.
var whites = func() (c [256]color.Color) { //nolint:gochecknoglobals // a constant table
	for a := range c {
		c[a] = color.NRGBA{R: 255, G: 255, B: 255, A: uint8(a)} //nolint:gosec // below 256
	}
	return c
}()

func (m *whiteMask) ColorModel() color.Model { return color.NRGBAModel }
func (m *whiteMask) Bounds() image.Rectangle { return image.Rect(0, 0, m.w, m.h) }
func (m *whiteMask) At(x, y int) color.Color { return whites[m.coverage[y*m.w+x]] }

// Opaque says so when the whole mask covers: its PNG then has no alpha.
func (m *whiteMask) Opaque() bool {
	for _, a := range m.coverage {
		if a != 255 {
			return false
		}
	}
	return true
}

// unpremultiply is c/a in 8 bits, rounded, at most 255 (a premultiplied value above its alpha is clamped).
func unpremultiply(c, a uint8) uint8 {
	v := (uint32(c)*255 + uint32(a)/2) / uint32(a)
	return uint8(min(v, 255)) //nolint:gosec // clamped
}
