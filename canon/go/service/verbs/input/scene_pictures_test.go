package inputverbs

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"image/png"
	"io"
	"math"
	"math/rand/v2"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
	"weak"

	"frostline/domain/fls1"
)

// In form 2 a message is written before the images it names, whatever their size, and each image once; in form 1 after them.
func TestForm2WritesAMessageBeforeItsImages(t *testing.T) {
	small, large := rawImage(fls1.FormatA8, 2, 1, []byte{0, 128}), rawImage(fls1.FormatRGBA8, 200, 200, make([]byte, 200*200*4))
	waited := rawImage(fls1.FormatA8, 1, 1, []byte{9})
	names := func(m fls1.RawImage) fls1.Contents {
		return fls1.Contents{Kind: fls1.ContentsImage, Hash: m.Hash, W: m.W, H: m.H, Format: m.Format}
	}
	feed := func() *tapFeed {
		return &tapFeed{frames: framed(t, hello(), scene0(1, fls1.NodeOp{ID: 1, Ctx: 1}, fls1.NodeOp{ID: 2, Ctx: 1}), small, large, waited,
			fls1.Commit{Seq: 2, Ops: []fls1.Op{
				fls1.PropsOp{ID: 1, Groups: 1 << fls1.GContents, Contents: names(large)},
				fls1.PropsOp{ID: 2, Groups: 1<<fls1.GContents | 1<<fls1.GWaits, Contents: names(small), Waits: names(waited)},
			}}, small, fls1.Bye{})}
	}
	for form, last := range map[int]string{1: "commit", 2: "img"} {
		out, s, end := runSceneForm(t, form, feed(), nil)
		if !errors.Is(end.err, errSceneBye) || s.refused != 0 || s.images != 3 {
			t.Fatalf("form %d: ended with %v, refused %d, images %d", form, end.err, s.refused, s.images)
		}
		var order []string
		imgs := map[string]int{}
		for _, h := range out.heads {
			if h.Img != "" {
				imgs[h.Img]++
				order = append(order, "img")
			} else if h.Tag != "" {
				order = append(order, h.Tag)
			}
		}
		if len(imgs) != 3 || imgs[waited.Hash.String()] != 1 {
			t.Errorf("form %d: images %v", form, imgs)
		}
		// the images come next to the commit, before a BYE
		if n := len(order); len(order) < 2 || order[n-1] != "bye" || order[n-2] != last || slices.Index(order, "commit") != map[int]int{1: n - 2, 2: n - 5}[form] {
			t.Errorf("form %d: %s", form, strings.Join(order, " "))
		}
	}
}

// A caller that takes no bytes ends the session, also when the write that failed was an image's.
func TestForm2EndsWithTheErrorOfAnImage(t *testing.T) {
	gone := errors.New("the pipe is closed")
	p := newPictures(func(fls1.Hash, *keptPNG) error { return gone })
	defer p.stop()
	img := rawImage(fls1.FormatA8, 2, 1, []byte{0, 128})
	if err := errors.Join(p.add([]fls1.RawImage{img}), p.finish()); !errors.Is(err, gone) {
		t.Fatalf("the makers said %v", err)
	}
	if err := p.add(nil); !errors.Is(err, gone) {
		t.Fatalf("the next message is not told: %v", err)
	}
}

// The smallest image is made first, the oldest once enough went before it, and one maker takes no large one.
func TestSmallImagesAreMadeFirst(t *testing.T) {
	size := func(n int) fls1.RawImage {
		return fls1.RawImage{Format: fls1.FormatA8, W: 1, H: 1, Pixels: make([]byte, n)}
	}
	p := &pictures{todo: []fls1.RawImage{size(pictureSmall + 1), size(3), size(2)}}
	var got []int
	for _, most := range []int{pictureSmall, math.MaxInt, pictureSmall, math.MaxInt} {
		if m, ok := p.next(most); ok {
			got = append(got, len(m.Pixels))
		} else {
			got = append(got, 0)
		}
	}
	if want := []int{2, 3, 0, pictureSmall + 1}; !slices.Equal(got, want) {
		t.Fatalf("taken %v, want %v", got, want)
	}
	p.todo = []fls1.RawImage{size(9)}
	for i := range picturePassed + 1 {
		p.todo = append(p.todo, size(1))
		if m, _ := p.next(math.MaxInt); (len(m.Pixels) == 9) != (i == picturePassed) {
			t.Fatalf("after %d others: %d bytes", i, len(m.Pixels))
		}
	}
}

// An image waits outside until it fits, not only until there is some room.
func TestWhatComesHasToFit(t *testing.T) {
	p := &pictures{}
	p.room = sync.NewCond(&p.mu)
	added := make(chan struct{})
	go func() {
		_ = p.add([]fls1.RawImage{{Pixels: make([]byte, pictureMostBytes-10)}, {Pixels: make([]byte, 20)}})
		close(added)
	}()
	select {
	case <-added:
		t.Fatal("it went in")
	case <-time.After(100 * time.Millisecond):
	}
	p.stop()
	<-added
}

// Images wait up to a bound, and then the message that brings more waits for them; stop lets it go.
func TestForm2HoldsABoundedHeapOfImages(t *testing.T) {
	hold := make(chan struct{})
	p := newPictures(func(fls1.Hash, *keptPNG) error { <-hold; return io.ErrClosedPipe })
	big := fls1.RawImage{Format: fls1.FormatA8, W: 4096, H: pictureMostBytes/2/4096 + 1, Pixels: make([]byte, pictureMostBytes/2+4096)}
	ctx, done := context.WithTimeout(t.Context(), 10*time.Second)
	defer done()
	added := make(chan struct{})
	go func() { _ = p.add([]fls1.RawImage{big, big, big, big}); close(added) }()
	select {
	case <-added:
		t.Fatal("four images past the bound went in at once")
	case <-time.After(100 * time.Millisecond):
	}
	close(hold)
	select {
	case <-added:
	case <-ctx.Done():
		t.Fatal("the message still waits after the makers ended")
	}
	p.stop()
}

func TestKeptHoldsItsBytes(t *testing.T) {
	k := kept{most: 10 << 10}
	for i := range 5 {
		k.put(fls1.Hash{byte(i)}, &keptPNG{size: 4 << 10})
	}
	k.put(fls1.Hash{9}, &keptPNG{size: 11 << 10})
	k.put(fls1.Hash{4}, &keptPNG{size: 4 << 10})
	if len(k.pngs) != 2 || k.bytes != 8<<10 || k.pngs[fls1.Hash{4}] == nil || k.pngs[fls1.Hash{3}] == nil {
		t.Fatalf("kept %d bytes in %d", k.bytes, len(k.pngs))
	}
}

// A large PNG comes in parts in form 2, whole in form 1, and what the parts hold is the PNG. Records of others may lie between them.
func TestForm2SendsALargeImageInParts(t *testing.T) {
	px := make([]byte, 300*300*4)
	noise := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a test's noise, so that its PNG is large
	for i := range px {
		if px[i] = 255; i%4 != 3 {
			px[i] = byte(noise.Uint32()) //nolint:gosec // its low byte
		}
	}
	img := rawImage(fls1.FormatRGBA8, 300, 300, px)
	whole := pngOf(t, img)
	if len(whole) < 3*sceneImagePart {
		t.Fatalf("a PNG of %d bytes", len(whole))
	}
	for form := 1; form <= 2; form++ {
		out, _, _ := runSceneForm(t, form, &tapFeed{frames: framed(t, hello(), scene0(1, fls1.NodeOp{ID: 1, Ctx: 1}), img, fls1.Commit{Seq: 2, Ops: []fls1.Op{
			fls1.PropsOp{ID: 1, Groups: 1 << fls1.GContents, Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: img.Hash, W: 300, H: 300}}}})}, nil)
		var got []byte
		parts := 0
		for i, h := range out.heads {
			if h.Img == "" {
				continue
			}
			if parts++; h.From != len(got) || h.Img != img.Hash.String() || form == 2 && (h.Of != len(whole) || h.Bytes > sceneImagePart) || (h.From == 0) != (h.W == 300) {
				t.Fatalf("form %d: part %+v after %d bytes", form, h, len(got))
			}
			got = append(got, out.bodies[i]...)
		}
		if !bytes.Equal(got, whole) || (form == 1) != (parts == 1) {
			t.Errorf("form %d: %d bytes in %d parts of a PNG of %d", form, len(got), parts, len(whole))
		}
	}
}

// slowOut takes each write a little late, as a line does that is full.
type slowOut struct{ bytes.Buffer }

func (s *slowOut) Write(b []byte) (int, error) {
	time.Sleep(200 * time.Microsecond)
	return s.Buffer.Write(b) //nolint:wrapcheck // a buffer's
}

// A feed that starts over (another page opens) drops an image and names it again while its parts are still on their way out. Its parts
// come in their order then, too: a reader that puts them together (live.py join_part) ends the session at one that does not fit.
func TestTwoWritesOfOneImageDoNotMixTheirParts(t *testing.T) {
	px := make([]byte, 400*400*4)
	noise := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a test's noise, so that its PNG is large
	for i := range px {
		if px[i] = 255; i%4 != 3 {
			px[i] = byte(noise.Uint32()) //nolint:gosec // its low byte
		}
	}
	img := rawImage(fls1.FormatRGBA8, 400, 400, px)
	shows := func(seq uint32) fls1.Commit {
		return fls1.Commit{Seq: seq, Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GContents,
			Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: img.Hash, W: 400, H: 400}}}}
	}
	start := scene0(1, fls1.NodeOp{ID: 1, Ctx: 1})
	out := &slowOut{}
	s := newSceneSession(out, 2)
	defer s.stop()
	if err := s.run(t.Context(), &tapFeed{frames: framed(t, hello(), start, img, shows(2), start, img, shows(2), start, img, shows(2), fls1.Bye{})}); !errors.Is(err, errSceneBye) {
		t.Fatal(err)
	}
	have, whole := 0, 0
	for _, h := range readScene(t, out.Bytes()).heads {
		if h.Img == "" {
			continue
		}
		if h.From == 0 {
			have = 0
		}
		if h.From != have {
			t.Fatalf("a part from %d after %d bytes", h.From, have)
		}
		if have += h.Bytes; have == h.Of {
			whole++
		}
	}
	if whole == 0 {
		t.Fatal("the image never came whole")
	}
}

// pngOf is the PNG of an image whose pixels the test goes on with.
func pngOf(t *testing.T, m fls1.RawImage) []byte {
	t.Helper()
	m.Pixels = bytes.Clone(m.Pixels)
	made, err := scenePNG(m)
	if err != nil {
		t.Fatal(err)
	}
	return bytes.Join(made.blocks, nil)
}

// lineOf takes so many bytes a second.
type lineOf int

func (l lineOf) Write(b []byte) (int, error) {
	time.Sleep(time.Duration(len(b)) * time.Second / time.Duration(l))
	return len(b), nil
}

// noisyFeed is an app that sends one picture of noise, of 16 MB, after another, and no message names them: some of them wait for one,
// the others go out as fast as the caller takes them. Each frame is one run of bytes, as it is when it was read out of the ring.
type noisyFeed struct {
	noise  []byte
	n      uint32
	format uint8
}

func (f *noisyFeed) Next(context.Context) ([]byte, error) {
	w, h := uint32(4000), uint32(4000)
	if f.format == fls1.FormatRGBA8 {
		w /= 4
	}
	binary.LittleEndian.PutUint32(f.noise, f.n)
	f.n++
	return fls1.AppendFrame(make([]byte, 0, len(f.noise)+128), rawImage(f.format, w, h, f.noise)) //nolint:wrapcheck // a test's
}

func (f *noisyFeed) Resync(context.Context, string) {}
func (f *noisyFeed) Why() string                    { return "" }
func (f *noisyFeed) RowsAhead(context.Context, int) {}
func (f *noisyFeed) Close() error                   { return nil }

// What a session holds of an app's pictures is bounded, whatever they are and however slowly the caller takes them.
func TestTheHeapOfASessionIsBounded(t *testing.T) {
	noise := make([]byte, 4000*4000)
	r := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a test's noise
	for i := 0; i < len(noise); i += 8 {
		binary.LittleEndian.PutUint64(noise[i:], r.Uint64())
	}
	for _, format := range []uint8{fls1.FormatRGBA8, fls1.FormatA8} {
		s := newSceneSession(lineOf(heapLine), 2)
		if err := s.run(t.Context(), &tapFeed{frames: framed(t, hello(), scene0(1, fls1.NodeOp{ID: 1, Ctx: 1}))}); !errors.Is(err, io.EOF) {
			t.Fatal(err)
		}
		runtime.GC()
		var m runtime.MemStats
		runtime.ReadMemStats(&m)
		before, most := m.HeapAlloc, uint64(0)
		ended := make(chan error, 1)
		go func() { ended <- s.run(t.Context(), &noisyFeed{noise: noise, format: format}) }()
		for began := time.Now(); time.Since(began) < heapFor; time.Sleep(10 * time.Millisecond) {
			runtime.GC() // what is held, not what is left to collect
			runtime.ReadMemStats(&m)
			most = max(most, m.HeapAlloc-min(before, m.HeapAlloc))
		}
		s.stop()
		if err := <-ended; !errors.Is(err, errLiveClosed) {
			t.Fatal(err)
		}
		if most > heapMost {
			t.Errorf("format %d: %d MB are held, over %d", format, most>>20, heapMost>>20)
		}
	}
}

const (
	heapLine = 16 << 20 // bytes a second that the caller takes
	heapFor  = 4 * time.Second
	heapMost = 120 << 20 // holdMostBytes, pictureMostBytes and keptMostBytes, the one that waits outside and the PNG being made
)

// Of the large images one is made at a time, and the others and the small ones go on meanwhile.
func TestOneLargeImageIsMadeAtATime(t *testing.T) {
	size := func(n int) fls1.RawImage { return fls1.RawImage{Pixels: make([]byte, n)} }
	p := &pictures{todo: []fls1.RawImage{size(pictureLarge + 1), size(pictureLarge + 2), size(pictureLarge)}}
	var got []int
	for range 3 {
		m, ok := p.next(math.MaxInt)
		if !ok {
			m = size(0)
		}
		got = append(got, len(m.Pixels))
	}
	p.large = false // it is made
	m, _ := p.next(math.MaxInt)
	if got = append(got, len(m.Pixels)); !slices.Equal(got, []int{pictureLarge, pictureLarge + 1, 0, pictureLarge + 2}) {
		t.Fatalf("taken %v", got)
	}
	p = newPictures(func(fls1.Hash, *keptPNG) error { return nil })
	defer p.stop()
	img := fls1.RawImage{Format: fls1.FormatA8, W: pictureLarge/1024 + 1, H: 1024, Pixels: make([]byte, pictureLarge+1024)}
	if err := errors.Join(p.add([]fls1.RawImage{img, img, img}), p.finish()); err != nil || p.large || p.bytes != 0 {
		t.Fatalf("%v; one is still being made: %v, %d bytes", err, p.large, p.bytes)
	}
}

// While the caller takes a PNG the pixels it was made of are not held, so the next image has their room.
func TestAPNGOnItsWayCountsAlone(t *testing.T) {
	hold := make(chan struct{})
	p := newPictures(func(fls1.Hash, *keptPNG) error { <-hold; return nil })
	defer p.stop()
	defer close(hold)
	plain := func(n int) fls1.RawImage {
		return fls1.RawImage{Format: fls1.FormatA8, W: 4096, H: uint64(n / 4096), Pixels: make([]byte, n)} //nolint:gosec // a size
	}
	added := make(chan struct{})
	go func() { _ = p.add([]fls1.RawImage{plain(pictureMostBytes), plain(pictureMostBytes / 2)}); close(added) }()
	select {
	case <-added:
	case <-time.After(20 * time.Second):
		t.Fatal("the pixels of an image that is made still take the room of the next")
	}
}

// And the pixels are gone from memory by then.
func TestThePixelsGoWhenThePNGIsMade(t *testing.T) {
	px := make([]byte, 1<<20)
	pixels := weak.Make(&px[0])
	held := make(chan bool, 1)
	p := newPictures(func(fls1.Hash, *keptPNG) error {
		runtime.GC()
		held <- pixels.Value() != nil
		return nil
	})
	defer p.stop()
	if err := p.add([]fls1.RawImage{{Format: fls1.FormatA8, W: 1024, H: 1024, Pixels: px}}); err != nil {
		t.Fatal(err)
	}
	px = nil
	if err := p.finish(); err != nil || <-held {
		t.Fatalf("%v; the pixels are still held while the caller takes the PNG", err)
	}
}

// The PNG made in an image's own pixels is the one that a copy gives.
func TestAPNGIsWhatACopyOfItsPixelsGives(t *testing.T) {
	r := rand.New(rand.NewPCG(3, 4)) //nolint:gosec // a test's noise
	const w, h = 61, 47
	for name, alpha := range map[string]func() byte{"noise": func() byte { return byte(r.Uint32()) }, "solid": func() byte { return 255 }} { //nolint:gosec // its low byte
		rgba, a8 := make([]byte, 4*w*h), make([]byte, w*h)
		wantRGBA, wantA8 := image.NewNRGBA(image.Rect(0, 0, w, h)), image.NewNRGBA(image.Rect(0, 0, w, h))
		for i := range a8 {
			a := alpha()
			a8[i] = a
			copy(wantA8.Pix[4*i:], []byte{255, 255, 255, a})
			for c := range 3 {
				rgba[4*i+c] = byte(r.IntN(int(a) + 1)) //nolint:gosec // at most a
				if wantRGBA.Pix[4*i+c] = rgba[4*i+c]; a != 0 {
					wantRGBA.Pix[4*i+c] = unpremultiply(rgba[4*i+c], a)
				}
			}
			rgba[4*i+3], wantRGBA.Pix[4*i+3] = a, a
		}
		for _, c := range []struct {
			want *image.NRGBA
			img  fls1.RawImage
		}{{wantRGBA, rawImage(fls1.FormatRGBA8, w, h, rgba)}, {wantA8, rawImage(fls1.FormatA8, w, h, a8)}} {
			var want bytes.Buffer
			if err := (&png.Encoder{CompressionLevel: png.BestSpeed}).Encode(&want, c.want); err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(pngOf(t, c.img), want.Bytes()) {
				t.Errorf("%s, format %d: another PNG", name, c.img.Format)
			}
		}
	}
	if _, err := scenePNG(fls1.RawImage{Format: fls1.FormatRGBA8, W: 2, H: 2, Pixels: make([]byte, 15)}); !errors.Is(err, fls1.ErrShape) {
		t.Errorf("an image that is short of a byte: %v", err)
	}
}

// An image whose PNG no relay frames comes at half the size, and says so: the page draws it into the same place, softer.
func TestAPNGTooLargeForAFrameComesAtHalfTheSize(t *testing.T) {
	const side = 4000
	px := make([]byte, side*side)
	r := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a test's noise
	for i := 0; i < len(px); i += 8 {
		binary.LittleEndian.PutUint64(px[i:], r.Uint64())
	}
	for x := range side { // an even top, to look at the mean
		px[x], px[side+x] = byte(40*(x%2)), 100
	}
	out, err := scenePNG(fls1.RawImage{Format: fls1.FormatA8, W: side, H: side, Pixels: px})
	if err != nil || out.size > pictureMostPNG || out.w != side/2 || out.h != side/2 {
		t.Fatalf("%d x %d in %d bytes, %v", out.w, out.h, out.size, err)
	}
	img, err := png.Decode(bytes.NewReader(bytes.Join(out.blocks, nil)))
	if err != nil {
		t.Fatal(err)
	}
	if c := color.NRGBAModel.Convert(img.At(7, 0)); c != (color.NRGBA{R: 255, G: 255, B: 255, A: 60}) {
		t.Errorf("the mean of 0, 40, 100 and 100 is %v", c)
	}
	// colours count by their alpha, and an odd edge has fewer pixels: red at 255 beside green at 85, then blue alone
	if got := halved([]byte{255, 0, 0, 255, 0, 255, 0, 85, 0, 0, 255, 9}, 3, 1, 4); !bytes.Equal(got, []byte{191, 64, 0, 170, 0, 0, 255, 9}) {
		t.Errorf("halved to %v", got)
	}
}

// partsOut counts the images whose last part is written, and knows whether that was the last thing written. It is called under the
// session's lock.
type partsOut struct {
	whole int
	last  bool
}

func (p *partsOut) Write(b []byte) (int, error) {
	var h sceneRecord
	if json.Unmarshal(b, &h) == nil && h.Of > 0 {
		if p.last = h.From+h.Bytes == h.Of; p.last {
			p.whole++
		}
	}
	return len(b), nil
}

// Once an image's last part is written, a write that is asked for is a new one: the reader may have let go of the image since.
func TestAWriteEndsWithItsLastPart(t *testing.T) {
	out := &partsOut{}
	s := newSceneSession(out, 2)
	defer s.stop()
	const images = 2000
	png := &keptPNG{blocks: [][]byte{make([]byte, sceneImagePart), {1}}, size: sceneImagePart + 1}
	ended := make(chan error, 1)
	go func() {
		var err error
		for i := 0; i < images && err == nil; i++ {
			err = s.writeBody(fls1.Hash{byte(i), byte(i >> 8), 1}, png) //nolint:gosec // a count
		}
		ended <- err
	}()
	for seen := 0; seen < images; {
		s.mu.Lock()
		if seen = out.whole; out.last && len(s.going) > 0 {
			s.mu.Unlock()
			t.Fatalf("image %d is whole and still on its way", seen)
		}
		s.mu.Unlock()
	}
	if err := <-ended; err != nil {
		t.Fatal(err)
	}
}

// stuck is a caller that takes nothing until it is let go.
type stuck struct{ let chan struct{} }

func (w stuck) Write(b []byte) (int, error) {
	<-w.let
	return len(b), nil
}

// What waits is bounded in number too: a picture of one pixel costs its name and a place in a row that is gone through for each one made.
func TestPicturesOfOnePixelAreBoundedToo(t *testing.T) {
	line := stuck{let: make(chan struct{})}
	s := newSceneSession(line, 2)
	defer s.stop()
	defer close(line.let)
	const lots = 40000
	for i := range lots {
		px := []byte{byte(i), byte(i >> 8), byte(i >> 16), 255}
		s.hold.take(rawImage(fls1.FormatRGBA8, 1, 1, px))
	}
	if n := len(s.hold.waiting); n == 0 || n > holdMostBytes/pictureLeast {
		t.Fatalf("%d wait for a message that names them", n)
	}
	ms := make([]fls1.RawImage, lots)
	for i := range ms {
		ms[i] = rawImage(fls1.FormatRGBA8, 1, 1, []byte{byte(i), byte(i >> 8), byte(i >> 16), 255})
	}
	go func() { _ = s.beside.add(ms) }()
	most, bytes := 0, 0
	for range 50 {
		time.Sleep(10 * time.Millisecond)
		s.beside.mu.Lock()
		most, bytes = max(most, len(s.beside.todo)), max(bytes, s.beside.bytes)
		s.beside.mu.Unlock()
	}
	if most < 1000 || most > pictureMostBytes/pictureLeast || bytes > pictureMostBytes {
		t.Fatalf("%d wait to be made, counted as %d bytes", most, bytes)
	}
	k := kept{most: keptMostBytes}
	for i := range lots {
		k.put(ms[i].Hash, &keptPNG{size: 70})
	}
	if len(k.pngs) > keptMostBytes/pictureLeast || len(k.pngs) != len(k.order) {
		t.Fatalf("%d are kept, %d in a row", len(k.pngs), len(k.order))
	}
}

// A picture that would not fit waits outside, whatever its size: the bound is not passed by one.
func TestWhatWaitsNeverPassesItsBound(t *testing.T) {
	// made first: what is timed below is the wait, not the making
	noise := [][]byte{noisy(0, 9_000_000), noisy(1, 9_000_000), noisy(2, 9_000_000)}
	line := stuck{let: make(chan struct{})}
	s := newSceneSession(line, 2)
	defer s.stop()
	defer close(line.let)
	added := make(chan struct{}, len(noise))
	go func() {
		for _, px := range noise {
			if s.beside.add([]fls1.RawImage{rawImage(fls1.FormatA8, 3000, 3000, px)}) != nil {
				return
			}
			added <- struct{}{}
		}
	}()
	most := 0
	look := func() {
		time.Sleep(10 * time.Millisecond)
		s.beside.mu.Lock()
		most = max(most, s.beside.bytes)
		s.beside.mu.Unlock()
	}
	for late := time.Now().Add(time.Minute); len(added) < 2 && time.Now().Before(late); {
		look() // a busy machine takes seconds to take them in
	}
	for range 100 {
		look() // the third stays outside
	}
	if most > pictureMostBytes || len(added) != 2 {
		t.Fatalf("%d of nine million bytes are in, %d bytes at most", len(added), most)
	}
}

// The device's end is heard though the caller takes nothing and a message waits for room.
func TestTheEndDoesNotWaitForRoom(t *testing.T) {
	line := stuck{let: make(chan struct{})}
	s := newSceneSession(line, 2)
	defer s.stop()
	defer close(line.let)
	ctx, stop := context.WithCancel(t.Context())
	defer stop()
	s.beside.mu.Lock()
	s.beside.bytes = pictureMostBytes // others are on their way
	s.beside.mu.Unlock()
	img := rawImage(fls1.FormatRGBA8, 1, 1, []byte{1, 2, 3, 255})
	s.hold.from = 1 << 30 // it is written as it comes
	ended := make(chan error, 1)
	go func() { ended <- s.run(ctx, &tapFeed{frames: framed(t, img)}) }()
	time.Sleep(50 * time.Millisecond)
	stop()
	select {
	case <-ended:
	case <-time.After(2 * time.Second):
		t.Fatal("it waits for room")
	}
}

func noisy(seed uint64, n int) []byte {
	px := make([]byte, n)
	v := seed*0x9e3779b97f4a7c15 + 1
	for i := range px {
		v ^= v << 13
		v ^= v >> 7
		v ^= v << 17
		px[i] = byte(v)
	}
	return px
}
