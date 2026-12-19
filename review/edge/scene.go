package main

import (
	"bytes"
	"compress/flate"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"time"
)

// The scene feed: what a page that draws a device itself is sent beside its pictures (INTERFACE-edge-feed.md, "Wire of the
// scene feed"). It takes the records of `frostline scene` as live.py carries them (docs/scene/FLS1.md §11) and gives the
// sender parts: STREAM (the FLS1 messages as one raw-deflate byte stream), IMAGE (PNGs, apart and unordered) and STATUS.
// The sender's loop alone calls it, so it holds no lock.

const (
	partStream = 1
	partImage  = 2
	partStatus = 3

	streamHead = 1 + 2 + 4          // part, stream, offset
	imageHead  = 1 + 16 + 1 + 4 + 4 // part, hash, level, offset, total

	unanswered  = 256 << 10       // stream bytes past the page's last read, beyond the stream's own start: a fresh stream is cheaper
	flateLevel  = 6               // 9 to 79 us a commit (MEASURED, FROM-scene-render-2 10:32Z)
	feedMessage = 16 << 20        // one FLS1 message, as the verb caps it (FLS1.md §9)
	feedHolds   = 96 << 20        // what one feed may keep (hello, base, log, stream, images); past it the page keeps its pictures
	againFloor  = time.Second     // a page's {"again"} restarts its stream at most this often: each costs a whole deflate
	againBurst  = 10              // and all of one link's feeds together restart this many on asks at once (againBudget)
	againEvery  = 6 * time.Second // then one more each this long
)

// againBudget is what a page's asks may restart across all the feeds of its link (#3383): a page that makes tiles anew in a
// loop, or asks for every device's stream, restarts no more than againBurst at once and one each againEvery after, whatever
// each feed's own floor allows. An ask past it waits its turn; none is dropped. nil: no budget (a feed made alone, in tests).
type againBudget struct {
	left float64
	at   time.Time
}

// take spends one restart at now, or says how long until there is one.
func (b *againBudget) take(now time.Time) (wait time.Duration) {
	if b == nil {
		return 0
	}
	if b.at.IsZero() {
		b.left, b.at = againBurst, now
	}
	if now.After(b.at) {
		b.left = min(againBurst, b.left+float64(now.Sub(b.at))/float64(againEvery))
		b.at = now
	}
	if b.left >= 1 {
		b.left--
		return 0
	}
	return max(time.Millisecond, time.Duration((1-b.left)*float64(againEvery)))
}

var errFeed = errors.New("scene feed")

// sceneHead is the part of a scene record's line the feed reads. Everything else is the verb's and is passed by.
type sceneHead struct {
	Scene      *int            `json:"scene"`
	W          float64         `json:"w"`
	H          float64         `json:"h"`
	Tag        string          `json:"tag"`
	Seq        uint32          `json:"seq"`
	Img        string          `json:"img"`
	Checkpoint *uint32         `json:"checkpoint"`
	Images     json.RawMessage `json:"images"` // names on a SNAPSHOT or checkpoint; a count on the verb's reply line
	Keep       []string        `json:"keep"`
	Ok         *bool           `json:"ok"`
}

// names reads a list of image names; anything else is none.
func names(raw json.RawMessage) (list []string, ok bool) {
	return list, len(raw) > 0 && json.Unmarshal(raw, &list) == nil
}

type sceneImage struct {
	hash  [16]byte
	png   []byte // what is sent: the PNG, or once reduced the JPEG or the lossless WebP
	level byte
	busy  bool   // being reduced: nothing of it goes yet
	next  int    // the first byte not yet sent
	again []span // parts sent and lost
	out   int    // parts on their way
	done  bool   // every byte was read by the page
	got   []span // what the page read, to know when all of it is in
	at    int    // order it came in: the newest goes first
}

type span struct{ from, to int }

// scenePart is a parcel's own: what it carried, so lost and read can say what to do.
type scenePart struct {
	kind   byte
	stream uint16
	from   int // stream offset, or image byte
	to     int
	image  *sceneImage
}

type sceneFeed struct {
	w, h float64

	// the scene as the server has sent it: the newest base, the records since, the images it names
	hello  []byte
	base   []byte
	log    [][]byte
	images map[[16]byte]*sceneImage
	came   int

	// the page's stream
	stream  uint16
	z       *flate.Writer
	zbuf    bytes.Buffer
	out     []byte // stream bytes from offset outAt
	outAt   int
	sent    int    // next stream offset to send
	again   []span // stream spans lost on their way
	applied int    // how far the page has applied the stream
	startAt int    // size of the stream's start (hello, base, the log since): a fresh stream costs this
	status  [][]byte
	fresh   bool // a new stream should start once there is a base
	ended   bool

	covered bool
	drawn   float64

	reduced  chan reduced  // photos made smaller off the loop: room for every one started, so a feed dropped unread blocks none
	reducing time.Duration // what making them smaller took
	toReduce []*sceneImage // photos that wait for one of the feed's reducePending turns
	pending  int           // reductions started and not collected

	imageBytes int // the images' bytes, kept as they come and go (holds)
	logBytes   int
	againAt    time.Time    // when a page's {"again"} last restarted the stream
	againAsked bool         // the page asked for its stream again: it restarts once againFloor has passed since the last time
	budget     *againBudget // its link's, shared by the link's feeds
}

// newSceneFeed is a device session's feed. Its streams count on from after: a new session on a name a page already showed
// goes on from that name's last stream, so the page sees a newer stream, opens it and drops the old scene.
func newSceneFeed(after uint16) *sceneFeed {
	return &sceneFeed{images: map[[16]byte]*sceneImage{}, fresh: true, reduced: make(chan reduced, reducePending), stream: after}
}

// put takes one record of `frostline scene`, in the server's order. An error ends the feed; the page keeps its pictures.
func (f *sceneFeed) put(r *record) error {
	if f.ended {
		return nil
	}
	var h sceneHead
	if err := json.Unmarshal(r.line, &h); err != nil {
		return fmt.Errorf("%w: a record that is none: %w", errFeed, err)
	}
	if len(r.body) > feedMessage {
		return fmt.Errorf("%w: a message of %d bytes", errFeed, len(r.body))
	}
	switch {
	case h.Ok != nil:
		return nil // the verb's reply: the session's end, which the server says as a status
	case h.Scene != nil:
		if h.W <= 0 || h.H <= 0 || h.W > 1e5 || h.H > 1e5 {
			return fmt.Errorf("%w: a display of %gx%g", errFeed, h.W, h.H)
		}
		f.w, f.h = h.W, h.H
		f.restart()
	case h.Img != "":
		hash, err := hashOf(h.Img)
		if err != nil {
			return err
		}
		if im := f.images[hash]; im != nil && (im.busy || im.level == 0 && bytes.Equal(im.png, r.body) || im.level != 0) {
			return nil // the same name is the same pixels (FLS1.md §6)
		}
		f.came++
		im := &sceneImage{hash: hash, png: r.body, at: f.came}
		if was := f.images[hash]; was != nil {
			f.imageBytes -= len(was.png)
		}
		f.images[hash] = im
		f.imageBytes += len(im.png)
		f.unqueue()
		if wantsReduce(r.body) {
			im.busy = true
			f.toReduce = append(f.toReduce, im)
			f.startReduce()
		}
	case h.Keep != nil:
		f.keep(h.Keep)
	case h.Checkpoint != nil:
		// the mirror's SNAPSHOT: the base a fresh stream starts from. A page that streams already has the scene.
		f.base, f.log, f.logBytes = r.body, nil, 0
		if list, ok := names(h.Images); ok {
			f.keep(list)
		}
	case h.Tag == "hello":
		f.hello, f.base, f.log, f.logBytes = r.body, nil, nil, 0
		f.restart()
	case h.Tag == "snapshot":
		f.base, f.log, f.logBytes = r.body, nil, 0
		if list, ok := names(h.Images); ok {
			f.keep(list)
		}
		f.write(r.body)
	case h.Tag == "commit" || h.Tag == "clock":
		if f.base == nil {
			return nil // before the first SNAPSHOT nothing applies
		}
		f.log = append(f.log, r.body)
		f.logBytes += len(r.body)
		f.write(r.body)
	case h.Tag == "bye":
		f.ended = true
		f.off("bye")
		f.drop()
	}
	if f.holds() > feedHolds { // a scene this large between checkpoints is not drawn: the page keeps its pictures
		f.ended = true
		f.off("too much")
		f.drop()
	}
	return nil
}

func hashOf(s string) (h [16]byte, err error) {
	if len(s) != 32 {
		return h, fmt.Errorf("%w: an image named %q", errFeed, s)
	}
	if _, err := hex.Decode(h[:], []byte(s)); err != nil {
		return h, fmt.Errorf("%w: an image named %q", errFeed, s)
	}
	return h, nil
}

// keep frees the images a base no longer names.
func (f *sceneFeed) keep(names []string) {
	keep := map[[16]byte]bool{}
	for _, s := range names {
		if h, err := hashOf(s); err == nil {
			keep[h] = true
		}
	}
	for h, im := range f.images {
		if !keep[h] {
			f.imageBytes -= len(im.png)
			delete(f.images, h)
		}
	}
	f.unqueue()
}

// unqueue lets go of waiting photos the scene no longer names, so all a feed keeps is counted by holds.
func (f *sceneFeed) unqueue() {
	f.toReduce = slices.DeleteFunc(f.toReduce, func(im *sceneImage) bool { return f.images[im.hash] != im })
}

// drop lets go of all the feed keeps but what is still to be said: an ended feed sends nothing more.
func (f *sceneFeed) drop() {
	f.images, f.imageBytes, f.toReduce = map[[16]byte]*sceneImage{}, 0, nil
	f.hello, f.base, f.log, f.logBytes = nil, nil, nil, 0
	f.z, f.out, f.again = nil, nil, nil
	f.zbuf = bytes.Buffer{}
}

// restart says the next stream starts afresh, from the base, once there is one.
func (f *sceneFeed) restart() {
	f.fresh = true
	f.z = nil
}

// begin opens stream n+1 with HELLO, the base and the log since: newest wins before encoding, the page skips nothing it was sent.
func (f *sceneFeed) begin() {
	f.stream++
	f.zbuf.Reset()
	z, _ := flate.NewWriter(&f.zbuf, flateLevel) // the level is valid
	f.z = z
	f.out, f.outAt, f.sent, f.applied, f.again = nil, 0, 0, 0, nil
	f.fresh, f.covered = false, false // the page covers nothing of a stream it has not opened
	for _, m := range append([][]byte{f.hello, f.base}, f.log...) {
		f.write(m)
	}
	f.startAt = len(f.out)
	line, _ := json.Marshal(map[string]any{"stream": f.stream, "w": f.w, "h": f.h}) // plain values
	f.status = append(f.status, line)
}

// write adds one FLS1 message to the page's stream, flushed so the page can apply it at once.
func (f *sceneFeed) write(m []byte) {
	if f.z == nil || len(m) == 0 {
		return
	}
	_, _ = f.z.Write(m) // into a bytes.Buffer: no error
	_ = f.z.Flush()
	f.out = append(f.out, f.zbuf.Bytes()...)
	f.zbuf.Reset()
	if f.outAt+len(f.out)-f.applied > f.startAt+unanswered {
		f.restart() // the page is so far behind that the scene as it is now costs less
	}
}

func (f *sceneFeed) off(why string) {
	line, _ := json.Marshal(map[string]any{"off": why, "stream": f.stream})
	f.status = append(f.status, line)
}

func (f *sceneFeed) ready() bool { return f.fresh && f.base != nil && f.hello != nil && f.w > 0 }

func (f *sceneFeed) due(now time.Time) (urgency, time.Duration) {
	f.collect()
	var againIn time.Duration // > 0: the page's ask waits this long for againFloor, or for its link's budget
	if f.againAsked {
		if wait := againFloor - now.Sub(f.againAt); wait > 0 && !f.againAt.IsZero() {
			againIn = wait
		} else if wait := f.budget.take(now); wait > 0 {
			againIn = wait
		} else {
			f.againAsked, f.againAt = false, now
			f.restart()
		}
	}
	if f.ready() || len(f.status) > 0 || len(f.again) > 0 || f.sent < f.outAt+len(f.out) && f.z != nil {
		return ahead, 0
	}
	if f.nextImage() != nil {
		return beside, 0
	}
	if againIn > 0 {
		return ahead, againIn
	}
	return beside, never
}

// collect takes the photos made smaller. One the scene no longer names is dropped.
func (f *sceneFeed) collect() {
	for {
		select {
		case r := <-f.reduced:
			r.im.busy, f.reducing, f.pending = false, f.reducing+r.took, f.pending-1
			if r.bytes != nil && f.images[r.im.hash] == r.im && r.im.next == 0 {
				f.imageBytes += len(r.bytes) - len(r.im.png)
				r.im.png, r.im.level = r.bytes, r.level
			}
		default:
			f.startReduce()
			return
		}
	}
}

// startReduce starts the waiting photos the scene still names, at most reducePending at once: a reduce goroutine's answer
// always has room in f.reduced, so one whose feed is gone still gives its slot back.
func (f *sceneFeed) startReduce() {
	for f.pending < reducePending && len(f.toReduce) > 0 {
		im := f.toReduce[0]
		f.toReduce = f.toReduce[1:]
		if f.images[im.hash] != im {
			im.busy = false
			continue
		}
		f.pending++
		go reduce(im, f.reduced)
	}
}

// nextImage is the newest image with bytes still to send.
func (f *sceneFeed) nextImage() *sceneImage {
	var best *sceneImage
	for _, im := range f.images {
		if im.busy || im.done || im.next >= len(im.png) && len(im.again) == 0 {
			continue
		}
		if best == nil || im.at > best.at {
			best = im
		}
	}
	return best
}

func (f *sceneFeed) take(r room) *parcel {
	if f.ready() {
		f.begin()
	}
	if len(f.status) > 0 {
		body := append([]byte{partStatus}, f.status[0]...)
		f.status = f.status[1:]
		return &parcel{of: &scenePart{kind: partStatus, stream: f.stream}, body: body, twice: true}
	}
	room := r.limit - packetHead - streamHead
	if room <= 0 {
		return nil
	}
	if f.z != nil {
		var s span
		switch {
		case len(f.again) > 0:
			s, f.again = f.again[0], f.again[1:]
			s.from = max(s.from, f.outAt)
			if s.from >= s.to {
				return f.take(r)
			}
		case f.sent < f.outAt+len(f.out):
			s = span{f.sent, f.outAt + len(f.out)}
		}
		if s.to > s.from {
			s.to = min(s.to, s.from+room)
			f.sent = max(f.sent, s.to)
			body := make([]byte, streamHead, streamHead+s.to-s.from)
			body[0] = partStream
			binary.LittleEndian.PutUint16(body[1:], f.stream)
			binary.LittleEndian.PutUint32(body[3:], uint32(s.from)) //nolint:gosec // an offset in one stream: a restart comes long before 4 GiB (unanswered)
			body = append(body, f.out[s.from-f.outAt:s.to-f.outAt]...)
			return &parcel{of: &scenePart{kind: partStream, stream: f.stream, from: s.from, to: s.to}, body: body, twice: true}
		}
	}
	im := f.nextImage()
	if im == nil {
		return nil
	}
	room = r.limit - packetHead - imageHead
	if room <= 0 {
		return nil
	}
	var s span
	if len(im.again) > 0 {
		s, im.again = im.again[0], im.again[1:]
	} else {
		s = span{im.next, len(im.png)}
	}
	s.to = min(s.to, s.from+room)
	im.next = max(im.next, s.to)
	im.out++
	body := make([]byte, imageHead, imageHead+s.to-s.from)
	body[0] = partImage
	copy(body[1:], im.hash[:])
	body[17] = im.level
	binary.LittleEndian.PutUint32(body[18:], uint32(s.from))      //nolint:gosec // within one image: at most feedMessage
	binary.LittleEndian.PutUint32(body[22:], uint32(len(im.png))) //nolint:gosec // at most feedMessage
	body = append(body, im.png[s.from:s.to]...)
	return &parcel{of: &scenePart{kind: partImage, from: s.from, to: s.to, image: im}, body: body}
}

// lost: a stream part goes again with the same bytes while its stream is the page's; an image part goes again while the
// scene still names the image. A status is sent again.
func (f *sceneFeed) lost(p *parcel) {
	part, ok := p.of.(*scenePart)
	if !ok {
		return
	}
	switch part.kind {
	case partStatus:
		if part.stream == f.stream {
			f.status = append([][]byte{p.body[1:]}, f.status...)
		}
	case partStream:
		if part.stream == f.stream && f.z != nil && part.to > f.applied {
			f.again = append(f.again, span{max(part.from, f.applied), part.to})
			slices.SortFunc(f.again, func(a, b span) int { return a.from - b.from })
		}
	case partImage:
		im := part.image
		im.out--
		if f.images[im.hash] == im && !im.done {
			im.again = append(im.again, span{part.from, part.to})
		}
	}
}

// read: the page has the parcel. For the stream only its own `read` counts, since the page applies in order.
func (f *sceneFeed) read(p *parcel) {
	part, ok := p.of.(*scenePart)
	if !ok || part.kind != partImage {
		return
	}
	im := part.image
	im.out--
	im.got = merge(append(im.got, span{part.from, part.to}))
	if len(im.got) == 1 && im.got[0].from == 0 && im.got[0].to == len(im.png) {
		im.done = true
	}
}

func merge(s []span) []span {
	slices.SortFunc(s, func(a, b span) int { return a.from - b.from })
	out := make([]span, 0, len(s))
	for _, x := range s {
		if n := len(out); n > 0 && x.from <= out[n-1].to {
			out[n-1].to = max(out[n-1].to, x.to)
			continue
		}
		out = append(out, x)
	}
	return out
}

// pageSays is what a page may say to its scene feed. Nothing in it is trusted.
type pageSays struct {
	Read   []int64  `json:"read"`
	Again  *int64   `json:"again"`
	Covers *bool    `json:"covers"`
	Stream *int64   `json:"stream"` // the stream the page's covers is about
	Drawn  *float64 `json:"drawn"`
}

// hear takes what the page says back (at most 1 KB, the edge's cap). What does not parse is ignored.
func (f *sceneFeed) hear(raw []byte) {
	var s pageSays
	if json.Unmarshal(raw, &s) != nil {
		return
	}
	if len(s.Read) == 2 && s.Read[0] == int64(f.stream) && f.z != nil {
		at := int(min(max(s.Read[1], 0), int64(f.sent))) // never past what went
		if at > f.applied {
			f.applied = at
			if cut := f.applied - f.outAt; cut > 0 {
				f.out = slices.Clone(f.out[cut:])
				f.outAt = f.applied
			}
		}
	}
	if s.Again != nil && *s.Again == int64(f.stream) && f.base != nil {
		f.againAsked = true // due restarts it, at most once in againFloor: a restart costs a whole deflate
	}
	if s.Covers != nil && s.Stream != nil {
		// a page on another stream covers nothing: an older stream's, or a tile made anew that has none yet (-1), whose
		// pictures must come at once (#3383)
		f.covered = *s.Covers && *s.Stream == int64(f.stream) && f.z != nil
	}
	if s.Drawn != nil && *s.Drawn >= 0 && *s.Drawn <= 1 {
		f.drawn = *s.Drawn
	}
}

// covers: the page draws all of the screen itself, so its pictures may rest. It is what the page said, on a stream it has.
func (f *sceneFeed) covers() bool { return f.covered && f.z != nil && !f.ended }

// holds is the memory the feed keeps, for the edge's accounting.
func (f *sceneFeed) holds() int {
	n := len(f.hello) + len(f.base) + len(f.out) + f.logBytes + f.imageBytes
	for _, s := range f.status {
		n += len(s)
	}
	return n
}
