package scenetap

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/hex"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// placesOn is every place on the page whose check holds, by reader.
func placesOn(t *testing.T, dir string) map[uint64]place {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(dir, DemandPage)) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	out := map[uint64]place{}
	for i := range places {
		w := [5]uint64{}
		for k := range w {
			w[k] = binary.LittleEndian.Uint64(b[placeAt+i*placeSize+8*k:])
		}
		if w[0] != 0 && w[4] == wordsCheck(w[:4]...) {
			out[w[0]] = place{epoch: w[1], pos: w[2]}
		}
	}
	return out
}

func eventually(t *testing.T, what string, within time.Duration, is func() bool) {
	t.Helper()
	for end := time.Now().Add(within); !is(); time.Sleep(2 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatal(what)
		}
	}
}

func TestAReaderSaysHowFarItIs(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 8<<20, 5)
	w.put(t, frame(tagCommit, 1, 2, 3, 4))
	s, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	// its place is on the page together with the first request, so the tap's first images already wait for it
	if got := placesOn(t, dir)[s.id]; got != (place{epoch: 5, pos: w.head}) {
		t.Fatalf("place %+v, want the ring's head %d", got, w.head)
	}
	other, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := placesOn(t, dir); len(got) != 2 {
		t.Fatalf("two readers, places %+v", got)
	}
	// each beat says it, and a reader that takes much says it sooner
	w.put(t, frame(tagHello, 1))
	next(t, s)
	eventually(t, "the next beat did not say it", 2*BeatEvery, func() bool { return placesOn(t, dir)[s.id].pos == w.head })
	from, told := placesOn(t, dir)[s.id].pos, 0
	for range 5 {
		w.put(t, frame(0x14, make([]byte, placeEvery)...))
		next(t, s)
		eventually(t, "a megabyte on it did not say it", BeatEvery/2, func() bool { return placesOn(t, dir)[s.id].pos >= from+placeEvery })
		from = placesOn(t, dir)[s.id].pos
		told++
	}
	if want, _ := page(t, dir); want != 2 || told != 5 {
		t.Fatalf("want %d: saying how far it is asks for nothing", want)
	}
	_ = s.Close()
	if got := placesOn(t, dir); len(got) != 1 || got[other.id] == (place{}) {
		t.Fatalf("after Close the place is free and the other reader's stays: %+v", got)
	}
	_ = other.Close()
}

// pageCount counts the reader's writes of the page.
type pageCount struct {
	Frames
	n atomic.Int32
}

func (c *pageCount) EditPage(ctx context.Context, name string, size int, wait time.Duration, create bool, edit func([]byte)) error {
	c.n.Add(1)
	return c.Frames.EditPage(ctx, name, size, wait, create, edit) //nolint:wrapcheck // the fake passes it on
}

// Small messages are read without a word about each: only the beat says how far the reader is.
func TestSmallMessagesCostNoPageWrites(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<20, 5)
	c := &pageCount{Frames: d}
	s, err := Open(t.Context(), c, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	start := time.Now()
	w.put(t, frame(tagHello, 1))
	w.put(t, seqFrame(tagSnapshot, 1, 10))
	for range 500 {
		w.put(t, frame(tagClock, 1))
	}
	for range 502 {
		next(t, s)
	}
	if most := 2 + int32(time.Since(start)/BeatEvery); c.n.Load() > most { //nolint:gosec // a few
		t.Fatalf("%d page writes for 502 small messages, at most %d", c.n.Load(), most)
	}
}

// heldPage lets a test fail the page's writes, or hold one back between its bytes and its return, as a stopped process does.
type heldPage struct {
	Frames
	hold, there chan struct{}
	mu          sync.Mutex
	fail        bool
}

func (p *heldPage) set(fail bool, hold, there chan struct{}) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.fail, p.hold, p.there = fail, hold, there
}

func (p *heldPage) EditPage(ctx context.Context, name string, size int, wait time.Duration, create bool, edit func([]byte)) error {
	p.mu.Lock()
	fail, hold, there := p.fail, p.hold, p.there
	p.hold, p.there = nil, nil
	p.mu.Unlock()
	if fail {
		return os.ErrDeadlineExceeded
	}
	err := p.Frames.EditPage(ctx, name, size, wait, create, edit)
	if hold != nil {
		close(there)
		<-hold
	}
	return err //nolint:wrapcheck // the fake passes it on
}

// A request for a SNAPSHOT reaches the page: when its write failed, and when it comes while the write of the one before it is
// still under way. A reader whose request is lost would wait for good.
func TestNoRequestIsLost(t *testing.T) {
	dir, d := openDir(t)
	newRing(t, dir, 1<<16, 5)
	p := &heldPage{Frames: d}
	s, err := Open(t.Context(), p, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	asked := func() uint64 { want, _ := page(t, dir); return want }
	was := asked()
	p.set(true, nil, nil)
	s.Resync(t.Context(), "the page is busy")
	if asked() != was {
		t.Fatal("this write did not fail: the test shows nothing")
	}
	hold, there := make(chan struct{}), make(chan struct{})
	p.set(false, hold, there)
	<-there // the beat has written it, and has not come back yet
	second := make(chan struct{})
	go func() {
		defer close(second)
		s.Resync(t.Context(), "and once more")
	}()
	eventually(t, "the second request was not made", time.Second, func() bool {
		s.mu.Lock()
		defer s.mu.Unlock()
		return s.want == 3
	})
	close(hold)
	<-second
	eventually(t, "a request is lost", 3*BeatEvery, func() bool { return asked() == was+2 })
}

// The beat and the reader both write the page, one at a time: a request that is on its way is not made a second time.
func TestARequestIsMadeOnce(t *testing.T) {
	dir, d := openDir(t)
	p := &heldPage{Frames: d}
	s := &Stream{frames: p, id: 99}
	s.bump(t.Context())
	was, _ := page(t, dir)
	s.want++
	hold, there := make(chan struct{}), make(chan struct{})
	p.set(false, hold, there)
	var both sync.WaitGroup
	both.Go(func() { s.bump(t.Context()) })
	<-there
	both.Go(func() { s.bump(t.Context()) })
	time.Sleep(50 * time.Millisecond) // for the second to get as far as it can
	close(hold)
	both.Wait()
	if want, _ := page(t, dir); want != was+1 {
		t.Fatalf("one request, and the page counts %d", want-was)
	}
}

// A page that does not check is made anew, and what its places said is not believed either.
func TestATornPageStartsWithoutPlaces(t *testing.T) {
	dir, d := openDir(t)
	p := make([]byte, demandSize)
	new(neighbours).say(p, 7, place{epoch: 1, pos: 100}, time.Now())
	binary.LittleEndian.PutUint64(p, demandMagic|1<<32)                            // and no check
	if err := os.WriteFile(filepath.Join(dir, DemandPage), p, 0o644); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
	s := &Stream{frames: d, id: 99, at: place{epoch: 1, pos: 500}}
	s.bump(t.Context())
	if got := placesOn(t, dir); len(got) != 1 || got[99].pos != 500 {
		t.Fatalf("places %+v", got)
	}
}

// The page as this side writes it: the tap's own test reads the same bytes (canon/stack/runner/tests/test_scene_tap.py,
// test_the_hosts_page_is_read_as_it_wrote_it).
func TestThePageTheTapReads(t *testing.T) {
	dir, d := openDir(t)
	now := time.Now()
	s := &Stream{frames: d, id: 0x0102030405060709, want: 1, at: place{epoch: 42, pos: 7654321}}
	s.bump(t.Context())
	s = &Stream{frames: d, id: 0x1112131415161719, at: place{epoch: 43, pos: 1234567}}
	s.seen.say(make([]byte, demandSize), s.id, s.at, now)
	s.bump(t.Context())
	got, err := os.ReadFile(filepath.Join(dir, DemandPage)) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	text, err := os.ReadFile(filepath.Join("testdata", "places.hex"))
	if err != nil {
		t.Fatal(err)
	}
	want, err := hex.DecodeString(string(bytes.Join(bytes.Fields(text), nil)))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got[:len(want)], want) || len(bytes.Trim(got[len(want):], "\x00")) != 0 {
		t.Fatalf("the page is\n%s", hex.Dump(got[:placeAt+3*placeSize]))
	}
}

func TestPlacesAreTakenAndFreed(t *testing.T) {
	const me = 99
	at := place{epoch: 1, pos: 500}
	mine := func(p []byte) int {
		for i := range places {
			if binary.LittleEndian.Uint64(p[placeAt+i*placeSize:]) == me {
				return i
			}
		}
		return -1
	}
	full := func() []byte { // eight other readers
		p := make([]byte, demandSize)
		for i := range uint64(places) {
			new(neighbours).say(p, 1+i, place{epoch: 1, pos: 100 * i}, time.Now())
		}
		return p
	}
	t0 := time.Now()
	t.Run("the first free one, then always the same", func(t *testing.T) {
		p, n := full(), neighbours{}
		clear(p[placeAt+5*placeSize:][:placeSize])
		n.say(p, me, at, t0)
		clear(p[placeAt+2*placeSize:][:placeSize])
		n.say(p, me, place{epoch: 1, pos: 501}, t0.Add(BeatEvery))
		if w := p[placeAt+5*placeSize:]; mine(p) != 5 || binary.LittleEndian.Uint64(w[16:]) != 501 || binary.LittleEndian.Uint64(w[24:]) != 2 {
			t.Fatalf("in place %d: %x", mine(p), w[:40])
		}
	})
	t.Run("one that does not check is free", func(t *testing.T) {
		p, n := full(), neighbours{}
		p[placeAt+3*placeSize+16]++
		if n.say(p, me, at, t0); mine(p) != 3 {
			t.Fatalf("in place %d", mine(p))
		}
	})
	t.Run("eight that live leave none", func(t *testing.T) {
		p, n := full(), neighbours{}
		for k := range 20 {
			now := t0.Add(time.Duration(k) * BeatEvery)
			for i := range uint64(places) {
				new(neighbours).say(p, 1+i, place{epoch: 1, pos: 100 * i}, now) // a reader of a still screen: only its beat moves
			}
			was := bytes.Clone(p)
			if n.say(p, me, at, now); !bytes.Equal(p, was) {
				t.Fatalf("beat %d: it took place %d", k, mine(p))
			}
		}
	})
	t.Run("one whose process died is free after placeStale", func(t *testing.T) {
		p, n := full(), neighbours{}
		n.say(p, me, at, t0)
		if n.say(p, me, at, t0.Add(placeStale-time.Millisecond)); mine(p) != -1 {
			t.Fatal("taken too soon")
		}
		if n.say(p, me, at, t0.Add(placeStale)); mine(p) != 0 {
			t.Fatalf("in place %d", mine(p))
		}
	})
	t.Run("a page of anything", func(t *testing.T) {
		p, n := bytes.Repeat([]byte{0xff}, demandSize), neighbours{}
		if n.say(p, me, at, t0); mine(p) != 0 {
			t.Fatalf("in place %d", mine(p))
		}
		was := bytes.Clone(p)
		n.say(p[:placeAt+places*placeSize-1], me, at, t0) // too short for the places: nothing
		if n.say(p, 0, at, t0); !bytes.Equal(p, was) {    // and nothing for a reader without a name
			t.Fatal("the page changed")
		}
	})
}

// A writer that keeps to the readers' places, as the tap does with images, never overruns one that reads slowly; the same
// writer without them does, at once.
func TestAWriterThatWaitsForThePlaceNeverOverruns(t *testing.T) {
	const capacity, images, size = 4 << 20, 60, 512 << 10 // seven times the ring
	run := func(t *testing.T, waits bool, within time.Duration) (got int, resyncs uint64) {
		t.Helper()
		dir, d := openDir(t)
		w := newRing(t, dir, capacity, 9)
		s, err := Open(t.Context(), d, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = s.Close() }()
		ctx, cancel := context.WithTimeout(t.Context(), within)
		defer cancel()
		written := make(chan struct{})
		go func() {
			defer close(written)
			w.put(t, frame(tagHello, 1))
			w.put(t, seqFrame(tagSnapshot, 1, 10))
			image := frame(0x14, make([]byte, size)...)
			for range images {
				for waits && ctx.Err() == nil && w.head-placesOn(t, dir)[s.id].pos+2*size > capacity {
					time.Sleep(time.Millisecond) // a tick
				}
				w.put(t, image)
			}
			w.put(t, frame(tagHello, 2)) // the end
		}()
		for {
			f, err := s.Next(ctx)
			if err != nil || f[4] == tagHello && f[5] == 2 { // the end, or it was overrun and nobody starts over for it
				<-written
				return got, s.Resyncs()
			}
			if f[4] == 0x14 {
				got++
				time.Sleep(3 * time.Millisecond) // what an image takes this side
			}
		}
	}
	if got, resyncs := run(t, true, 20*time.Second); got != images || resyncs != 0 {
		t.Fatalf("waiting: %d of %d images, %d starts over", got, images, resyncs)
	}
	if got, resyncs := run(t, false, time.Second); resyncs == 0 {
		t.Fatalf("not waiting: %d of %d images and no start over: this test shows nothing", got, images)
	}
}

// A slow reader that falls behind starts every reader over, so it asks later each time. One that keeps up asks at once.
func TestASlowReaderDoesNotAskAgainAndAgain(t *testing.T) {
	t0 := time.Now()
	at := t0.Add
	t.Run("one that kept up until now", func(t *testing.T) { // a tap that knows no places: eight times a second
		l := slowness{level: t0}
		for k := range 100 {
			now := at(time.Duration(k) * 125 * time.Millisecond)
			if w := l.wait(now); w != 0 {
				t.Fatalf("time %d: it waits %v", k, w)
			}
			l.level = now
		}
	})
	t.Run("a slow one", func(t *testing.T) {
		l, now := slowness{level: t0}, t0
		for k, want := range []time.Duration{2, 4, 8, 16, 30, 30} {
			now = now.Add(2 * time.Second) // and it has not read everything since it was started over
			got := l.wait(now)
			if got != want*time.Second {
				t.Fatalf("time %d: it waits %v, want %d s", k, got, want)
			}
			now = now.Add(got)
			l.level = now
		}
		if got := l.wait(now.Add(slowForgiven + slowMost)); got != slowPause {
			t.Fatalf("after a long good time it waits %v", got)
		}
	})
	t.Run("a slow one that was quick for a moment", func(t *testing.T) { // its line had saved up room while it waited
		l := slowness{level: t0}
		l.wait(at(2 * time.Second))
		l.level = at(4 * time.Second)
		if got := l.wait(at(4500 * time.Millisecond)); got != 2*slowPause {
			t.Fatalf("it waits %v", got)
		}
	})
}

// A slow reader beside a quick one: what the quick one is sent does not start over because of it more than now and then.
func TestASlowReaderWaitsBeforeItStartsTheOthersOver(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 1)
	s, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	start := func() {
		w.put(t, frame(tagHello, 1))
		w.put(t, seqFrame(tagSnapshot, 1, 10))
	}
	overrun := func() {
		t.Helper()
		s.slow.level = time.Now().Add(-slowAfter) // it has been slow for a second
		for range 40 {
			w.put(t, seqFrame(tagCommit, 2, 4000))
		}
		ctx, cancel := context.WithTimeout(t.Context(), 60*time.Millisecond)
		defer cancel()
		if f, err := s.Next(ctx); err == nil {
			t.Fatalf("a frame: %x", f)
		}
	}
	asked := func() uint64 { want, _ := page(t, dir); return want }
	start()
	next(t, s)
	next(t, s)
	was := asked()
	overrun()
	if asked() != was || s.askAt.IsZero() {
		t.Fatal("it waits before it asks")
	}
	start() // another reader asked: that is its start too, and it asks no more
	if f := next(t, s); f[4] != tagHello || s.Why() != "" || !s.askAt.IsZero() {
		t.Fatalf("tag %x, why %q", f[4], s.Why())
	}
	next(t, s)
	overrun()
	if asked() != was || time.Until(s.askAt) < slowPause {
		t.Fatal("the second time it waits longer")
	}
	s.askAt = time.Now().Add(100 * time.Millisecond)
	w.put(t, seqFrame(tagCommit, 3, 10)) // what comes meanwhile is dropped
	ctx, cancel := context.WithTimeout(t.Context(), 300*time.Millisecond)
	defer cancel()
	if f, err := s.Next(ctx); err == nil {
		t.Fatalf("a frame: %x", f)
	}
	if asked() != was+1 {
		t.Fatalf("and then asks: %d, was %d", asked(), was)
	}
	start()
	if f := next(t, s); f[4] != tagHello || s.Why() != whyBehind {
		t.Fatalf("tag %x, why %q", f[4], s.Why())
	}
}

// A reader that had read everything a moment ago is not slow, however long it has been there: it asks at once when a tap that
// knows no places runs over it.
func TestAReaderThatKeptUpAsksAtOnce(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 1)
	s, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	look := func() {
		t.Helper()
		ctx, cancel := context.WithTimeout(t.Context(), 60*time.Millisecond)
		defer cancel()
		if f, err := s.Next(ctx); err == nil {
			t.Fatalf("a frame: %x", f)
		}
	}
	w.put(t, frame(tagHello, 1))
	next(t, s)
	s.slow.level = time.Now().Add(-time.Hour)
	look()
	was, _ := page(t, dir)
	for range 40 {
		w.put(t, seqFrame(tagCommit, 2, 4000))
	}
	look()
	if want, _ := page(t, dir); want != was+1 {
		t.Fatalf("it asked %d times", want-was)
	}
}

func TestWhyTheStreamStartedOver(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 1)
	s, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	starts := func(want string) {
		t.Helper()
		w.put(t, frame(tagHello, 1))
		w.put(t, seqFrame(tagSnapshot, 1, 10))
		if f := next(t, s); f[4] != tagHello || s.Why() != want {
			t.Fatalf("tag %x, why %q, want %q", f[4], s.Why(), want)
		}
		if f := next(t, s); f[4] != tagSnapshot || s.Why() != want {
			t.Fatalf("tag %x, why %q, want %q", f[4], s.Why(), want)
		}
	}
	look := func() { // one that finds nothing to hand out
		t.Helper()
		ctx, cancel := context.WithTimeout(t.Context(), 60*time.Millisecond)
		defer cancel()
		if f, err := s.Next(ctx); err == nil {
			t.Fatalf("a frame: %x", f)
		}
	}
	starts(whyFirst)
	starts("") // the tap started over by itself, or for another reader
	s.Resync(t.Context(), "a caller's reason")
	starts("a caller's reason")
	for range 40 {
		w.put(t, seqFrame(tagCommit, 2, 4000))
	}
	look()
	starts(whyBehind)
	w.epoch, w.head = 2, 0 // the tap ended and began again
	w.header(t)
	look()
	starts(whyRing)
}
