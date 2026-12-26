// Package scenetap reads a device's scene stream: the FLS1 messages (docs/scene/FLS1.md) that DisplayHost's scene tap
// (runtime/arm-genuine-ca/scene_tap.h) writes to the ring FRAMES/scene.fls1 while a host reader holds the lease on
// FRAMES/scene.demand.
//
// Everything in FRAMES is guest-written. This package only frames: it bounds every length before it allocates, re-reads the
// ring header after each copy to catch an overwrite, and hands out whole frames. The caller (the relay) decodes and
// validates every message with frostline/domain/fls1 and its caps before anything reaches a viewer.
//
// Each Stream has its own cursor, so two readers of one device each get a valid stream: HELLO, then a SNAPSHOT, then
// COMMIT/CLOCK/RAWIMAGE. SNAPSHOT/COMMIT seq is renumbered per reader from 1. Each says on the demand page how far it has read
// (place.go), and the tap writes images only while little is unread. A reader that falls more than the ring behind all the
// same asks the tap for a SNAPSHOT, a slow one not again and again, and drops everything until the next HELLO; a SNAPSHOT
// another reader asked for passes through (the relay's mirror resets on it).
package scenetap

import (
	"cmp"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"sync"
	"time"

	"frostline/adapters/guest"
	"frostline/internal/sampler"
)

// Names in FRAMES and the formats of scene_tap.h.
const (
	DemandPage = "scene.demand"
	RingFile   = "scene.fls1"
	// RowsPage holds, while a reader asks for them (rows.go), how many points above and below the screen the app's lists make their rows
	RowsPage = "scene.rows"

	demandMagic = 0x44534C46 // 'FLSD'
	demandSize  = 4096
	ringMagic   = 0x52534C46 // 'FLSR'
	ringHead    = 4096

	// MaxRing bounds the ring file the host opens; MaxFrame one frame (FLS1's 16 MiB message cap plus the length field).
	MaxRing  = 256 << 20
	MaxFrame = 16<<20 + 5

	// BeatEvery keeps the lease (the tap idles 2 s after the last beat); Poll is the wait between empty reads.
	BeatEvery = 250 * time.Millisecond
	Poll      = 4 * time.Millisecond
	lockWait  = 50 * time.Millisecond

	tagHello    = 0x10
	tagSnapshot = 0x11
	tagCommit   = 0x12
	tagClock    = 0x13
)

// Why the stream starts over (Stream.Why): what this reader asked the tap for a SNAPSHOT for.
const (
	whyFirst  = "the reader started"
	whyBehind = "the reader fell behind the ring"
	whyRing   = "the ring started over"
)

// ErrNoTap means the device has no scene ring yet (an older kit, or the tap is off: no pins for this runtime).
var ErrNoTap = errors.New("scene tap: no ring")

// Frames is what a Stream needs of a device's FRAMES folder (a *guest.Directory).
type Frames interface {
	OpenRanges(ctx context.Context, name string, limit int64) (*guest.Ranges, error)
	EditPage(ctx context.Context, name string, size int, wait time.Duration, create bool, edit func([]byte)) error
	Exists(ctx context.Context, name string) (bool, error)
	Publish(ctx context.Context, name string, body []byte) error
	Swap(ctx context.Context, name string, body []byte) (bool, error)
	Remove(ctx context.Context, name string) error
}

// Stream is one reader of a device's scene ring.
type Stream struct {
	frames Frames
	stop   chan struct{}
	sameAs func(ctx context.Context, r *guest.Ranges) bool
	now    func() uint64
	ring   *guest.Ranges
	done   chan struct{}
	wake   chan struct{} // the beat is wanted now: another placeEvery bytes are read
	askAt  time.Time     // it fell behind and asks for a SNAPSHOT then; zero: it does not wait to ask
	// asked is why this reader last asked for a SNAPSHOT, until its HELLO comes; why is the asked of the last HELLO
	asked, why string
	slow       slowness
	seen       neighbours // under page
	form       int        // the form of the feed this reader knows, 1 or 2 (place.go)

	epoch   uint64
	synced  int // 0 waiting for HELLO, 1 HELLO seen (a SNAPSHOT must follow), 2 streaming
	resyncs uint64
	pos     uint64
	cap     uint64
	id      uint64 // names this reader's place on the page; 0: it has none
	once    sync.Once
	reach   uint64 // how far the tap writes now
	seq     uint32
	torn    bool       // the last look found half a header, or a record that is none
	waits   bool       // this ring's tap waits for its readers' places, and says reach; an older one does neither
	page    sync.Mutex // one write of the page at a time, so that a SNAPSHOT owed is asked for once
	rows    int        // what this reader wants on RowsPage (under page); 0: nothing

	mu   sync.Mutex
	want uint64 // the SNAPSHOT requests so far
	told uint64 // of those, the ones the page has: when it has fewer, one is owed, and the next beat writes it
	at   place  // how far this reader is
	said place  // the last one it tried to say on the page
}

// Open starts the lease, asks the tap for a SNAPSHOT and opens the ring. same reports whether FRAMES/scene.fls1 is still the
// file r reads (nil: never re-checked). now is the host's CLOCK_MONOTONIC in ns, 0 when it cannot be read (nil: CLOCK
// stamps pass as the tap wrote them). form is the form of the feed this reader knows, 1 or 2 (FLS1 5.2). The lease ends with Close
// or when ctx ends.
func Open(ctx context.Context, frames Frames, form int, same func(ctx context.Context, r *guest.Ranges) bool, now func() uint64) (*Stream, error) {
	s := &Stream{form: form, frames: frames, sameAs: same, now: now, stop: make(chan struct{}), done: make(chan struct{}), want: 1,
		asked: whyFirst, id: readerID(), wake: make(chan struct{}, 1)}
	// the cursor starts at the ring's head, and only then does the page ask for a SNAPSHOT (want is set): the tap's answer
	// is written after the cursor, never behind it
	if err := s.open(ctx); err != nil && !errors.Is(err, ErrNoTap) && !errors.Is(err, errTorn) {
		return nil, err
	}
	s.bump(ctx)
	go s.beat(ctx)
	return s, nil
}

// bump writes the page: beat + 1, how far this reader is, and want + 1 when a SNAPSHOT is owed. A page that is torn, foreign or
// missing is rewritten from zero (it is guest-writable: nothing in it is believed).
func (s *Stream) bump(ctx context.Context) {
	s.page.Lock()
	defer s.page.Unlock()
	s.mu.Lock()
	want, owed, at := s.want, s.want != s.told, s.at
	s.said = at // also when the write fails: the next one is the next beat's, or placeEvery bytes on
	s.mu.Unlock()
	alone := false
	err := s.frames.EditPage(ctx, DemandPage, demandSize, lockWait, true, func(p []byte) {
		w0 := binary.LittleEndian.Uint64(p[0:])
		w := [3]uint64{w0, binary.LittleEndian.Uint64(p[8:]), binary.LittleEndian.Uint64(p[16:])}
		if w0&0xffff_ffff != demandMagic || w0>>32 != 1 || binary.LittleEndian.Uint64(p[24:]) != demandCheck(w[0], w[1], w[2]) {
			clear(p)
			w = [3]uint64{demandMagic | 1<<32, 0, 0}
		}
		if owed {
			w[1]++
		}
		w[2]++
		if w[2] == 0 { // 0 is "released"
			w[2] = 1
		}
		binary.LittleEndian.PutUint64(p[0:], w[0])
		binary.LittleEndian.PutUint64(p[8:], w[1])
		binary.LittleEndian.PutUint64(p[16:], w[2])
		binary.LittleEndian.PutUint64(p[24:], demandCheck(w[0], w[1], w[2]))
		alone = s.seen.say(p, s.id, at, s.form, time.Now())
	})
	if err == nil {
		s.mu.Lock()
		s.told = want // one asked for meanwhile is still owed
		s.mu.Unlock()
	}
	s.sayRows(ctx, alone)
}

func demandCheck(w0, want, beat uint64) uint64 { return wordsCheck(w0, want, beat) }

// wordsCheck is st_words_check: the check word the page, its places and the ring's header carry.
func wordsCheck(words ...uint64) uint64 {
	h := uint64(0xcbf29ce484222325)
	for _, w := range words {
		h ^= w
		h *= 0x9e3779b97f4a7c15
		h ^= h >> 29
	}
	return h
}

// beat renews the lease every BeatEvery, and says how far the reader is once it has read placeEvery more, until Close or ctx
// ends: a keepalive, whose period is the point. A guest that holds the page's lock holds up this goroutine, never the reading.
func (s *Stream) beat(ctx context.Context) {
	defer close(s.done)
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		select {
		case <-s.stop:
		case <-ctx.Done():
		}
		cancel()
	}()
	for sampler.PauseOrWake(ctx, BeatEvery, s.wake) == nil {
		if ctx.Err() == nil { // a wake that lands with the end loses to it
			s.bump(ctx)
		}
	}
}

// moved notes how far the reader is, and wakes the beat to say so when that is another ring, or placeEvery past what the page
// has. One that waits to ask (askAt) says no place: it drops what comes at the speed of memory, and pictures would wait for it as
// for the quickest reader there is.
func (s *Stream) moved() {
	s.mu.Lock()
	s.at = place{epoch: s.epoch, pos: s.pos}
	if !s.askAt.IsZero() {
		s.at = place{}
	}
	due := s.at.epoch != s.said.epoch || s.at.pos-s.said.pos >= placeEvery
	s.mu.Unlock()
	if due {
		select {
		case s.wake <- struct{}{}:
		default: // woken already
		}
	}
}

// Resync asks the tap for a fresh SNAPSHOT (a viewer's RESYNC, why) and drops frames until it arrives.
func (s *Stream) Resync(ctx context.Context, why string) {
	s.resyncs++
	s.ask(ctx, why)
}

// Why says what this reader had asked the tap for when the stream last started over (the last HELLO that Next returned), "" when
// it had not asked: another reader did, or the tap itself.
func (s *Stream) Why() string { return s.why }

// ask asks the tap for a fresh SNAPSHOT and drops frames until it arrives.
func (s *Stream) ask(ctx context.Context, why string) {
	s.asked = why
	s.mu.Lock()
	s.want++
	s.mu.Unlock()
	s.synced = 0
	s.bump(ctx)
}

// Close stops the lease at once (the tap idles within 2 s), frees this reader's place and releases the ring.
func (s *Stream) Close() error {
	s.once.Do(func() { close(s.stop) })
	<-s.done
	s.leave()
	s.RowsAhead(context.Background(), 0)
	if s.ring != nil {
		return s.ring.Close() //nolint:wrapcheck // plain close
	}
	return nil
}

// Resyncs counts SNAPSHOT requests after the first (overruns, a replaced ring, Resync).
func (s *Stream) Resyncs() uint64 { return s.resyncs }

type header struct{ epoch, head, cap uint64 }

// readAt reads from the ring. A ring shorter than that is one the tap is making (the file is there before its size is) or has
// just ended: the next look opens it anew.
func (s *Stream) readAt(p []byte, off int64) error {
	err := s.ring.ReadAt(p, off)
	if errors.Is(err, guest.ErrTooLarge) || errors.Is(err, guest.ErrChanged) {
		return errTorn
	}
	return err //nolint:wrapcheck // guest read error
}

func (s *Stream) header() (header, error) {
	var b [48]byte
	if err := s.readAt(b[:], 0); err != nil {
		return header{}, err
	}
	w0 := binary.LittleEndian.Uint64(b[0:])
	h := header{binary.LittleEndian.Uint64(b[8:]), binary.LittleEndian.Uint64(b[16:]), binary.LittleEndian.Uint64(b[24:])}
	if w0&0xffff_ffff != ringMagic || w0>>32 != 1 || binary.LittleEndian.Uint64(b[32:]) != ringCheck(h) {
		return header{}, errTorn
	}
	if h.cap < 4096 || h.cap > MaxRing-ringHead || int64(h.cap)+ringHead > s.ring.Size() {
		return header{}, errTorn
	}
	s.waits, s.reach = false, 0
	if v := binary.LittleEndian.Uint64(b[40:]); v>>48 == ringMark(h.epoch) {
		s.waits, s.reach = true, v&(1<<48-1)
	}
	return h, nil
}

// ringMark marks the word after the header as that ring's (scene_tap.h ST_RING_REACH).
func ringMark(epoch uint64) uint64 { return wordsCheck(epoch)>>48 | 1 }

var errTorn = errors.New("scene tap: torn or foreign ring header")

func ringCheck(h header) uint64 { return wordsCheck(ringMagic|1<<32, h.epoch, h.head, h.cap) }

// open (re)opens the ring at its current head. What the tap wrote before is behind the cursor, so a caller that opens a
// ring after the page asked (step) asks again.
func (s *Stream) open(ctx context.Context) error {
	if s.ring != nil {
		_ = s.ring.Close()
		s.ring = nil
	}
	r, err := s.frames.OpenRanges(ctx, RingFile, MaxRing)
	if err != nil {
		if guest.IsMissing(err) {
			return ErrNoTap
		}
		return fmt.Errorf("scene tap ring: %w", err)
	}
	s.ring = r
	h, err := s.header()
	if err != nil {
		return err
	}
	s.epoch, s.cap, s.pos, s.synced, s.slow.level = h.epoch, h.cap, h.head, 0, time.Now()
	s.moved()
	return nil
}

// Next returns the next whole FLS1 frame (u32 BE length, tag, payload). It waits for one; it returns ctx's error when ctx
// ends. A device with no ring (yet) waits for one.
func (s *Stream) Next(ctx context.Context) ([]byte, error) {
	var out []byte
	reopenAt := time.Time{}
	err := sampler.Until(ctx, sampler.GuestRing, Poll, func(ctx context.Context) (bool, error) {
		f, err := s.step(ctx, &reopenAt)
		out = f
		return f != nil, err
	})
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller's own cancel, or the ring's named failure
	}
	if out == nil { // Until ends without an error only when the probe returned a frame
		return nil, errNoFrame
	}
	return out, nil
}

// step reads what the ring holds now: the next frame, or nil when there is none yet (then the sampler waits a poll).
func (s *Stream) step(ctx context.Context, reopenAt *time.Time) ([]byte, error) {
	for {
		if !s.askAt.IsZero() && !time.Now().Before(s.askAt) {
			s.askAt = time.Time{}
			s.moved() // it has a place again, and the request brings it to the page
			s.Resync(ctx, whyBehind)
		}
		if s.ring == nil || (!reopenAt.IsZero() && time.Now().After(*reopenAt)) {
			*reopenAt = time.Time{}
			if err := s.open(ctx); err != nil {
				if errors.Is(err, ErrNoTap) || errors.Is(err, errTorn) {
					return nil, nil // no ring yet, or one being made: look again
				}
				return nil, err
			}
			// a ring that appeared after Open (the tap makes it on the lease's first tick, HELLO and SNAPSHOT with it) or
			// that replaced the last one: its opening frames are behind the cursor, so the tap is asked again
			s.ask(ctx, cmp.Or(s.asked, whyRing))
		}
		f, err := s.read()
		s.moved()
		s.torn = s.torn && err != nil
		switch {
		case err == nil && f != nil:
			if out := s.accept(f); out != nil {
				return out, nil
			}
			continue
		case errors.Is(err, errLost):
			s.fellBehind(ctx, time.Now())
			return nil, nil // and wait a poll: a guest that keeps the ring moving gets one page write per look
		case errors.Is(err, errTorn) && !s.torn: // it may have met the tap in the middle of its header: the next look tells
			s.torn = true
			return nil, nil
		case errors.Is(err, errTorn), errors.Is(err, errNewEpoch):
			if s.ring != nil {
				_ = s.ring.Close() // reopened on the next look, which asks for a SNAPSHOT
				s.ring = nil
			}
			s.resyncs++
			return nil, nil // and wait a poll: a guest that flips the epoch gets one reopen per look
		case err != nil:
			return nil, err
		}
		s.slow.level = time.Now()
		// nothing new: a replaced ring (the tap started over) is found by its epoch or by its inode
		if s.sameAs != nil && reopenAt.IsZero() && !s.sameAs(ctx, s.ring) {
			*reopenAt = time.Now()
			s.resyncs++
			continue
		}
		return nil, nil
	}
}

// fellBehind: the ring ran over this reader, which goes on at its head. What comes is dropped until the next HELLO, and one is
// asked for now or, by a slow reader, later (slowness). Another reader's HELLO does as well (accept). A tap that does not wait for
// places runs over quick readers too, so there it is asked for at once, as before the places.
func (s *Stream) fellBehind(ctx context.Context, now time.Time) {
	wait := time.Duration(0)
	if s.askAt.IsZero() && s.waits {
		wait = s.slow.wait(now)
	}
	s.slow.level = now
	switch {
	case !s.askAt.IsZero(): // it waits already
	case wait == 0:
		s.Resync(ctx, whyBehind)
	default:
		s.synced, s.askAt = 0, now.Add(wait)
	}
}

var (
	errNoFrame  = errors.New("scene tap: no frame")
	errLost     = errors.New("scene tap: reader fell behind the ring")
	errNewEpoch = errors.New("scene tap: the ring started over")
)

// copyOut copies bytes of the record at the cursor. The tap may write there meanwhile: when its header says so afterwards, they
// are not to be used and the reader has fallen behind. The word after the header counts for that too (scene_tap.h ST_RING_REACH):
// the head moves only after a record's bytes, that word before them.
func (s *Stream) copyOut(p []byte, off uint64) error {
	if err := s.readAt(p, int64(ringHead+off)); err != nil { //nolint:gosec // off <= cap <= MaxRing
		return err
	}
	h, err := s.header()
	switch {
	case err != nil:
		return err
	case h.epoch != s.epoch:
		return errNewEpoch
	case max(h.head, s.reach)-s.pos > s.cap:
		s.pos = h.head
		return errLost
	}
	return nil
}

// read copies the record at the cursor: (nil, nil) when there is none yet.
func (s *Stream) read() ([]byte, error) {
	for {
		h, err := s.header()
		if err != nil {
			return nil, err
		}
		if h.epoch != s.epoch || h.cap != s.cap {
			return nil, errNewEpoch
		}
		if h.head == s.pos {
			return nil, nil
		}
		if h.head < s.pos || h.head-s.pos > s.cap {
			s.pos = h.head
			return nil, errLost
		}
		off := s.pos % s.cap
		if off+4 > s.cap {
			s.pos += s.cap - off
			continue
		}
		var lb [4]byte
		if err := s.copyOut(lb[:], off); err != nil {
			return nil, err
		}
		n := uint64(binary.LittleEndian.Uint32(lb[:]))
		if n == 0 {
			s.pos += s.cap - off
			continue
		}
		if n < 5 || n > MaxFrame || off+4+n > s.cap || s.pos+4+n > h.head {
			return nil, errTorn
		}
		f := make([]byte, n)
		if err := s.copyOut(f, off+4); err != nil {
			return nil, err
		}
		if uint64(binary.BigEndian.Uint32(f)) != n-4 {
			return nil, errTorn
		}
		s.pos += 4 + n
		return f, nil
	}
}

// accept applies the reader's sync state and seq renumbering; nil drops the frame.
func (s *Stream) accept(f []byte) []byte {
	tag := f[4]
	switch {
	case tag == tagHello:
		s.synced, s.askAt = 1, time.Time{}
		s.why, s.asked = s.asked, ""
		return f
	case s.synced == 0:
		return nil
	case tag == tagSnapshot:
		if len(f) < 9 {
			return nil
		}
		s.synced = 2
		s.seq++
		binary.LittleEndian.PutUint32(f[5:], s.seq)
		return f
	case tag == tagClock:
		if s.now != nil {
			restamp(f, s.now())
		}
		return f
	case tag == tagCommit:
		if s.synced == 1 || len(f) < 9 {
			return nil // after HELLO only a SNAPSHOT starts the scene; CLOCK and RAWIMAGE before it pass
		}
		s.seq++
		binary.LittleEndian.PutUint32(f[5:], s.seq)
		return f
	default:
		return f
	}
}

// restamp makes CLOCK's host_mono_ns the host's CLOCK_MONOTONIC (the relay stamps input acks from it). DisplayHost writes
// its own monotonic clock, which is the host's unless the device runs in a time namespace: a stamp in the past within a
// second of now is kept (exact), anything else is replaced by the read time (late by at most one poll).
func restamp(f []byte, now uint64) {
	if len(f) < 21 || now == 0 {
		return
	}
	guestNS := binary.LittleEndian.Uint64(f[13:])
	if guestNS <= now && now-guestNS < uint64(time.Second) {
		return
	}
	binary.LittleEndian.PutUint64(f[13:], now)
}
