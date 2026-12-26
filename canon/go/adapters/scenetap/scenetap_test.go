package scenetap

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/domain/fls1"
)

// ringWriter writes scene_tap.h's ring format (runtime/arm-genuine-ca/scene_tap.h st_ring_put), for the reader's tests.
type ringWriter struct {
	f          *os.File
	epoch, cap uint64
	head       uint64
	old        bool // as a tap from before the readers' places, which knows no word after the header
}

// reach says how far the writer writes now, before it does.
func (w *ringWriter) reach(t *testing.T, to uint64) {
	t.Helper()
	b := make([]byte, 8)
	if w.old {
		return
	}
	binary.LittleEndian.PutUint64(b, ringMark(w.epoch)<<48|to)
	if _, err := w.f.WriteAt(b, 40); err != nil {
		t.Fatal(err)
	}
}

func newRing(t *testing.T, dir string, capacity, epoch uint64) *ringWriter {
	t.Helper()
	f, err := os.OpenFile(filepath.Join(dir, RingFile), os.O_RDWR|os.O_CREATE|os.O_TRUNC, 0o644) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	if err := f.Truncate(int64(ringHead + capacity)); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
	w := &ringWriter{f: f, epoch: epoch, cap: capacity}
	w.reach(t, 0)
	w.header(t)
	t.Cleanup(func() { _ = f.Close() })
	return w
}

func (w *ringWriter) header(t *testing.T) {
	t.Helper()
	b := make([]byte, 40)
	binary.LittleEndian.PutUint64(b[0:], ringMagic|1<<32)
	binary.LittleEndian.PutUint64(b[8:], w.epoch)
	binary.LittleEndian.PutUint64(b[16:], w.head)
	binary.LittleEndian.PutUint64(b[24:], w.cap)
	binary.LittleEndian.PutUint64(b[32:], ringCheck(header{w.epoch, w.head, w.cap}))
	if _, err := w.f.WriteAt(b, 0); err != nil {
		t.Fatal(err)
	}
}

func (w *ringWriter) put(t *testing.T, msg []byte) {
	t.Helper()
	off := w.head % w.cap
	took := 4 + uint64(len(msg))
	if off+took > w.cap {
		took += w.cap - off
	}
	w.reach(t, w.head+took)
	if off+4+uint64(len(msg)) > w.cap {
		if off+4 <= w.cap {
			_, _ = w.f.WriteAt([]byte{0, 0, 0, 0}, int64(ringHead+off)) //nolint:gosec // a test file
		}
		w.head += w.cap - off
		off = 0
	}
	var l [4]byte
	binary.LittleEndian.PutUint32(l[:], uint32(len(msg))) //nolint:gosec // a test file
	_, _ = w.f.WriteAt(l[:], int64(ringHead+off))         //nolint:gosec // a test file
	_, _ = w.f.WriteAt(msg, int64(ringHead+off+4))        //nolint:gosec // a test file
	w.head += 4 + uint64(len(msg))
	w.header(t)
}

func frame(tag byte, payload ...byte) []byte {
	b := make([]byte, 5, 5+len(payload))
	binary.BigEndian.PutUint32(b, uint32(1+len(payload))) //nolint:gosec // a test file
	b[4] = tag
	return append(b, payload...)
}

// seqFrame is a SNAPSHOT/COMMIT with seq (u32 LE) then filler.
func seqFrame(tag byte, seq uint32, filler int) []byte {
	p := make([]byte, 4+filler)
	binary.LittleEndian.PutUint32(p, seq)
	return frame(tag, p...)
}

func openDir(t *testing.T) (string, *guest.Directory) {
	t.Helper()
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "frames"), 0o755); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
	anchor, err := os.Open(root) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = anchor.Close() })
	d, err := guest.Open(context.Background(), anchor, "frames", uint32(os.Getuid())) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = d.Close() })
	return filepath.Join(root, "frames"), d
}

func page(t *testing.T, dir string) (want, beat uint64) {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(dir, DemandPage)) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	if len(b) != demandSize || binary.LittleEndian.Uint64(b) != demandMagic|1<<32 {
		t.Fatalf("page %x", b[:32])
	}
	want, beat = binary.LittleEndian.Uint64(b[8:]), binary.LittleEndian.Uint64(b[16:])
	if binary.LittleEndian.Uint64(b[24:]) != demandCheck(binary.LittleEndian.Uint64(b), want, beat) {
		t.Fatal("page check")
	}
	return want, beat
}

func next(t *testing.T, s *Stream) []byte {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	f, err := s.Next(ctx)
	if err != nil {
		t.Fatalf("Next: %v", err)
	}
	return f
}

func TestLeaseHelloSnapshotAndRenumber(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 7)
	w.put(t, seqFrame(tagCommit, 90, 3)) // before the reader: never seen
	s, err := Open(context.Background(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	want, beat := page(t, dir)
	if want != 1 || beat == 0 { // 0 is no lease; the second beat can be there already: opening the ring wakes it
		t.Fatalf("want %d beat %d", want, beat)
	}
	// the reader starts at the head: frames before the next HELLO are dropped, then a SNAPSHOT must follow it
	go func() {
		time.Sleep(20 * time.Millisecond)
		w.put(t, seqFrame(tagCommit, 91, 3))
		w.put(t, frame(tagHello, 1, 0, 1, 0))
		w.put(t, seqFrame(tagCommit, 92, 3)) // a COMMIT between HELLO and SNAPSHOT is dropped
		w.put(t, seqFrame(tagSnapshot, 93, 5))
		w.put(t, seqFrame(tagCommit, 94, 3))
		w.put(t, frame(0x13, 1, 2, 3))
		w.put(t, seqFrame(tagCommit, 95, 3))
	}()
	got := [][]byte{next(t, s), next(t, s), next(t, s), next(t, s), next(t, s)}
	tags := []byte{got[0][4], got[1][4], got[2][4], got[3][4], got[4][4]}
	if !bytes.Equal(tags, []byte{tagHello, tagSnapshot, tagCommit, tagClock, tagCommit}) {
		t.Fatalf("tags %x", tags)
	}
	for i, wantSeq := range map[int]uint32{1: 1, 2: 2, 4: 3} {
		if seq := binary.LittleEndian.Uint32(got[i][5:]); seq != wantSeq {
			t.Fatalf("frame %d seq %d, want %d", i, seq, wantSeq)
		}
	}
	time.Sleep(BeatEvery + 100*time.Millisecond)
	if _, b2 := page(t, dir); b2 <= beat {
		t.Fatal("no beat")
	}
	_ = s.Close()
	_, b3 := page(t, dir)
	time.Sleep(BeatEvery + 100*time.Millisecond)
	if _, b4 := page(t, dir); b4 != b3 {
		t.Fatal("beat after Close")
	}
}

func TestOverrunAsksForASnapshot(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 4096, 1)
	s, err := Open(context.Background(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	w.put(t, frame(tagHello, 1))
	w.put(t, seqFrame(tagSnapshot, 1, 10))
	if f := next(t, s); f[4] != tagHello {
		t.Fatal("hello")
	}
	if f := next(t, s); f[4] != tagSnapshot {
		t.Fatal("snapshot")
	}
	for i := range 400 { // far more than the ring holds while the reader sleeps
		w.put(t, seqFrame(tagCommit, uint32(10+i), 20)) //nolint:gosec // a test file
	}
	before, _ := page(t, dir)
	go func() {
		time.Sleep(30 * time.Millisecond)
		w.put(t, frame(tagHello, 1))
		w.put(t, seqFrame(tagSnapshot, 500, 10))
	}()
	if f := next(t, s); f[4] != tagHello {
		t.Fatalf("after an overrun the next frame is the new HELLO, got %x", f[4])
	}
	if f := next(t, s); f[4] != tagSnapshot || binary.LittleEndian.Uint32(f[5:]) != 2 {
		t.Fatal("snapshot seq continues")
	}
	if after, _ := page(t, dir); after != before+1 || s.Resyncs() != 1 {
		t.Fatalf("want %d -> %d, resyncs %d", before, after, s.Resyncs())
	}
}

func TestForgedRecordsAreRefused(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 3)
	s, err := Open(context.Background(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	// a record whose inner length disagrees, then one claiming more than the head
	bad := frame(tagHello, 1, 2, 3)
	binary.BigEndian.PutUint32(bad, 99)
	w.put(t, bad)
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if f, err := s.Next(ctx); err == nil {
		t.Fatalf("forged frame passed: %x", f)
	}
	// a torn header: the reader waits, it never trusts it
	_, _ = w.f.WriteAt(make([]byte, 40), 0)
	ctx2, cancel2 := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel2()
	if _, err := s.Next(ctx2); err == nil {
		t.Fatal("torn header read")
	}
	// a symlink in place of the ring is never followed
	_ = os.Remove(filepath.Join(dir, RingFile))
	if err := os.Symlink("/etc/passwd", filepath.Join(dir, RingFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := d.OpenRanges(context.Background(), RingFile, MaxRing); err == nil {
		t.Fatal("followed a link")
	}
}

func TestNoRingWaits(t *testing.T) {
	_, d := openDir(t)
	s, err := Open(context.Background(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()
	start := time.Now()
	if _, err := s.Next(ctx); err == nil || time.Since(start) > time.Second {
		t.Fatalf("Next without a ring: %v after %v", err, time.Since(start))
	}
}

// TestFixtureRoutesComeThroughTheRing writes each recorded route into a ring twice its largest message, so it wraps, and reads every
// message back as it was written, with SNAPSHOT/COMMIT renumbered from 1.
func TestFixtureRoutesComeThroughTheRing(t *testing.T) {
	var wraps uint64
	for _, route := range []string{"spring-curves", "drag-coast", "push-pop", "sheet-detent", "glass-overlap"} {
		t.Run(route, func(t *testing.T) {
			b, err := os.ReadFile(filepath.Join("..", "..", "domain", "fls1", "testdata", route+".fls1")) //nolint:gosec // a test file
			if err != nil {
				t.Fatal(err)
			}
			frames, _, err := fls1.ReadTrace(b, nil)
			if err != nil {
				t.Fatal(err)
			}
			largest := 0
			for _, f := range frames {
				largest = max(largest, 4+len(f.Raw))
			}
			dir, d := openDir(t)
			w := newRing(t, dir, uint64(max(4096, 2*(largest+4))), 3) //nolint:gosec // a test file
			s, err := Open(context.Background(), d, 1, nil, nil)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = s.Close() }()
			var seq uint32
			for i, f := range frames {
				msg := append([]byte{byte(len(f.Raw) >> 24), byte(len(f.Raw) >> 16), byte(len(f.Raw) >> 8), byte(len(f.Raw))}, f.Raw...)
				w.put(t, msg)
				got := next(t, s)
				if tag := msg[4]; tag == tagSnapshot || tag == tagCommit {
					seq++
					if n := binary.LittleEndian.Uint32(got[5:]); n != seq {
						t.Fatalf("message %d seq %d, want %d", i, n, seq)
					}
					copy(got[5:9], msg[5:9])
				}
				if !bytes.Equal(got, msg) {
					t.Fatalf("message %d (tag %#x, %d bytes) changed in the ring", i, msg[4], len(msg))
				}
			}
			wraps += w.head / w.cap
			if s.Resyncs() != 0 {
				t.Fatalf("%d resyncs", s.Resyncs())
			}
		})
	}
	if wraps < 5 {
		t.Fatalf("the rings wrapped %d times in all", wraps)
	}
}

func TestClockRestamp(t *testing.T) {
	clock := func(mono uint64) []byte {
		p := make([]byte, 20)
		binary.LittleEndian.PutUint64(p[8:], mono)
		return frame(tagClock, p...)
	}
	now := uint64(50 * time.Second)
	f := clock(now - uint64(3*time.Millisecond))
	restamp(f, now)
	if binary.LittleEndian.Uint64(f[13:]) != now-uint64(3*time.Millisecond) {
		t.Fatal("a stamp on the host's clock was replaced")
	}
	for _, guest := range []uint64{now + 1, now - uint64(2*time.Second), 7} {
		f := clock(guest)
		restamp(f, now)
		if binary.LittleEndian.Uint64(f[13:]) != now {
			t.Fatalf("stamp %d kept", guest)
		}
	}
}

// A fresh device has no ring when the reader opens: the tap makes it on the lease's first tick and writes HELLO and a
// SNAPSHOT at once, before the reader's next look. The reader opens at the ring's head, past them, so it must ask again:
// before, it waited for a SNAPSHOT nobody asked for and the first session on a device streamed nothing (lab 5, 12-17).
func TestARingMadeAfterOpenIsReadFromAFreshSnapshot(t *testing.T) {
	dir, d := openDir(t)
	s, err := Open(context.Background(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	asked, _ := page(t, dir)
	w := newRing(t, dir, 4096, 1) // the tap's first tick: the ring, HELLO, the SNAPSHOT for `asked`, a COMMIT
	w.put(t, frame(tagHello, 1))
	w.put(t, seqFrame(tagSnapshot, 1, 8))
	w.put(t, seqFrame(tagCommit, 2, 8))
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if f, err := s.Next(ctx); err == nil {
		t.Fatalf("a frame from behind the cursor: %x", f)
	}
	if again, _ := page(t, dir); again <= asked {
		t.Fatalf("the reader opened the ring past its SNAPSHOT and did not ask again (want %d, then %d)", asked, again)
	}
	w.put(t, frame(tagHello, 1)) // the tap answers the new want
	w.put(t, seqFrame(tagSnapshot, 1, 8))
	w.put(t, seqFrame(tagCommit, 2, 8))
	for i, tag := range []byte{tagHello, tagSnapshot, tagCommit} {
		if f := next(t, s); f[4] != tag {
			t.Fatalf("frame %d: tag %#x, want %#x", i, f[4], tag)
		}
	}
	if s.Resyncs() != 0 {
		t.Fatalf("%d resyncs: a ring's first SNAPSHOT is not a resync", s.Resyncs())
	}
}

// The tap makes the ring's file and only then gives it its size, and cuts it when the last lease ends. A reader that looks in
// between looks again; its feed does not end.
func TestARingWithoutItsSizeIsLookedAtAgain(t *testing.T) {
	dir, d := openDir(t)
	if err := os.WriteFile(filepath.Join(dir, RingFile), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	s, err := Open(t.Context(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	waits := func(when string) {
		t.Helper()
		ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
		defer cancel()
		if f, err := s.Next(ctx); !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("%s: frame %x, %v", when, f, err)
		}
	}
	waits("an empty file")
	w := newRing(t, dir, 1<<16, 1)
	waits("a new ring")
	w.put(t, frame(tagHello, 1))
	w.put(t, seqFrame(tagSnapshot, 1, 8))
	if a, b := next(t, s), next(t, s); a[4] != tagHello || b[4] != tagSnapshot {
		t.Fatalf("tags %#x %#x", a[4], b[4])
	}
	w.put(t, seqFrame(tagCommit, 2, 8))
	if err := w.f.Truncate(ringHead); err != nil {
		t.Fatal(err)
	}
	waits("a ring that has just ended")
	w = newRing(t, dir, 1<<16, 2)
	waits("another ring")
	w.put(t, frame(tagHello, 1))
	next(t, s)
	at := w.head
	w.put(t, seqFrame(tagSnapshot, 2, 800))
	if err := w.f.Truncate(int64(ringHead + at + 100)); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
	waits("a ring that is cut in the middle of a record")
}

// A look at the ring's header can meet the tap in the middle of writing it. That is no reason to start everybody over: the next look
// is right. A header or a record that stays wrong still is one.
func TestHalfAHeaderIsLookedAtAgain(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 1<<16, 5)
	s, err := Open(t.Context(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	w.put(t, frame(tagHello, 1))
	w.put(t, seqFrame(tagSnapshot, 1, 10))
	next(t, s)
	next(t, s)
	was, _ := page(t, dir)
	reopen := time.Time{}
	look := func() []byte {
		t.Helper()
		f, err := s.step(t.Context(), &reopen)
		if err != nil {
			t.Fatal(err)
		}
		return f
	}
	half := func() { // the new head, and the check of the old one
		if _, err := w.f.WriteAt([]byte{1, 2, 3}, 16); err != nil {
			t.Fatal(err)
		}
	}
	for k := range 3 { // each time anew, not once for good
		half()
		if f := look(); f != nil {
			t.Fatalf("time %d: a frame: %x", k, f)
		}
		w.header(t)
		w.put(t, seqFrame(tagCommit, 2, 10))
		if f := look(); len(f) < 5 || f[4] != tagCommit {
			t.Fatalf("time %d: the next look finds %x", k, f)
		}
	}
	if want, _ := page(t, dir); want != was || s.Resyncs() != 0 {
		t.Fatalf("%d SNAPSHOTs asked for, %d resyncs", want-was, s.Resyncs())
	}
	half()
	look()
	look()
	w.header(t)
	look()
	if want, _ := page(t, dir); want != was+1 || s.Resyncs() != 1 {
		t.Fatalf("a header that stays wrong: %d SNAPSHOTs asked for, %d resyncs", want-was, s.Resyncs())
	}
	w.put(t, frame(tagHello, 1))
	look()
	bad := frame(tagClock, 1, 2, 3)
	binary.BigEndian.PutUint32(bad, 99)
	w.put(t, bad)
	w.put(t, frame(tagClock, 4, 5, 6))
	for range 3 {
		if f := look(); f != nil {
			t.Fatalf("a frame from after a record that is none: %x", f)
		}
	}
	if s.Resyncs() != 2 {
		t.Fatalf("a record that is none: %d resyncs", s.Resyncs())
	}
}
