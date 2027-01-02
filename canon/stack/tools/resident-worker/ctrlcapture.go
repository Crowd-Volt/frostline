package main

// frame.capture (CTRL-SPEC.md, "Version 2 frame.capture"): one frame DisplayHost renders for this request, copied into a
// sealed memfd, with a host capture receipt. The request-number freshness is render on demand's (#1261,
// frostline_demand.fresh_frame): only an answer to this call's own request number counts, and every file under frames/
// is guest-writable, so nothing there can switch the request off or vouch for older pixels. With "held" (the host holds
// the device clock still) nothing is requested: the standing frame is copied.

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"math"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const (
	demandPage        = "display.demand"
	demandMagic       = 0x4D444C46 // 'FLDM'
	demandPageSize    = 4096
	statsMagic        = 0x53444C46 // 'FLDS'
	statsOffset       = 256
	captureMaxBytes   = 64 << 20
	captureKind       = "frostline.capture/1"
	mfdCloexecSealing = mfdCloexec | mfdSealing // F_ADD_SEALS, sealAll: handoff.go
)

// Timings (variables for tests): the wake-up rewrite period, and how long a missing activity record is waited for before
// the request is called unanswerable. A record that is there but torn (DisplayHost mid-update, which a starved host can
// stretch past any fixed bound) is waited for until the capture's own time is up instead: frostline_demand's rule (#2835).
var (
	capturePoke     = 200 * time.Millisecond
	captureNoRecord = 250 * time.Millisecond
	captureHook     func(attempt int) // tests: runs after the copy's first bracket read, before the copy
	closedHook      func(attempt int) // tests: runs right after the bracket's closing read; anything read after it is outside
)

// captureWaitOver reports whether a capture's wait for DisplayHost (a copy to end, a coherent record, a request's frame, a
// native answer) due by until has ended: at until. A variable only so that a test can hold the wait open until its fake
// DisplayHost has acted, so the answer it checks is about a known state whatever the host's load.
var captureWaitOver = func(until time.Time) bool { return !time.Now().Before(until) }

// demandCheck is the page's check word: the same mix as frostline_demand.check and DisplayHost's fldemand_check.
func demandCheck(w0, want, beat uint64) uint64 {
	h := uint64(0xCBF29CE484222325)
	for _, w := range []uint64{w0, want, beat} {
		h ^= w
		h *= 0x9E3779B97F4A7C15
		h ^= h >> 29
	}
	return h
}

func demandBytes(want, beat uint64) []byte {
	w0 := uint64(demandMagic) | 1<<32
	b := make([]byte, 32)
	binary.LittleEndian.PutUint64(b[0:], w0)
	binary.LittleEndian.PutUint64(b[8:], want)
	binary.LittleEndian.PutUint64(b[16:], beat)
	binary.LittleEndian.PutUint64(b[24:], demandCheck(w0, want, beat))
	return b
}

// ahead: a is at or after b on the 64-bit request ring.
func ahead(a, b uint64) bool { return a-b < 1<<63 }

// servedOf reads the activity record's served field, seq-checked. rec: a coherent record was read; torn: the record is
// there but a writer was mid-update on every try (ask again; never take it for "no record").
func servedOf(fr string) (served uint64, rec, torn bool) {
	fd, err := openRegular(fr+"/display.present", syscall.O_RDONLY)
	if err != nil {
		return 0, false, false
	}
	defer func() { _ = syscall.Close(fd) }()
	for range 4 {
		raw := make([]byte, actSize)
		if n, err := preadFull(fd, raw, actOffset); err != nil || n != actSize {
			return 0, false, false
		}
		seq := binary.LittleEndian.Uint64(raw[8:16])
		if seq&1 != 0 {
			torn = true
			continue
		}
		again := make([]byte, 16)
		if n, err := preadFull(fd, again, actOffset); err != nil || n != 16 || binary.LittleEndian.Uint64(again[8:16]) != seq {
			torn = true
			continue
		}
		if binary.LittleEndian.Uint32(raw[0:4]) != actMagic || binary.LittleEndian.Uint32(raw[4:8]) != 1 {
			return 0, false, false
		}
		return binary.LittleEndian.Uint64(raw[48:56]), true, false
	}
	return 0, false, torn
}

// presentMagic is FLPR, DisplayHost's present record at display.present + 0: u32 magic, u32 version 1, u64 seq. seq is
// odd while DisplayHost copies a frame into display.rgba (in place) and even after (genuine_ca_output.m cvpres).
const presentMagic = 0x52504C46

// presentSeq reads FLPR's seq. ok false: no present record (an older DisplayHost, FROSTLINE_PRESENT_RECORD=0, or foreign).
func presentSeq(fr string) (uint64, bool) {
	seq, _, ok := presentRecord(fr)
	return seq, ok
}

// renderMediaMost bounds a present record's render_media: seconds of CLOCK_MONOTONIC, below a century of uptime. The core,
// live.py and the page bound it alike; canon/ci/tests/test_render_media_bound.py pins all four to one
// number.
const renderMediaMost = 3.2e9

// presentRecord reads FLPR's seq and the media time DisplayHost rendered the bracketed frame for: render_media, at
// display.present + 32, written inside the odd window with the copy (genuine_ca_output.m cvpres). The record is
// guest-written: media is 0 unless it is a finite number in (0, renderMediaMost). ok false as presentSeq.
func presentRecord(fr string) (uint64, float64, bool) {
	fd, err := openRegular(fr+"/display.present", syscall.O_RDONLY)
	if err != nil {
		return 0, 0, false
	}
	defer func() { _ = syscall.Close(fd) }()
	raw := make([]byte, 40)
	n, err := preadFull(fd, raw, 0)
	if err != nil || n < 16 ||
		binary.LittleEndian.Uint32(raw[0:4]) != presentMagic || binary.LittleEndian.Uint32(raw[4:8]) != 1 {
		return 0, 0, false
	}
	media := 0.0
	if n == 40 {
		if m := math.Float64frombits(binary.LittleEndian.Uint64(raw[32:40])); m > 0 && m < renderMediaMost {
			media = m
		}
	}
	return binary.LittleEndian.Uint64(raw[8:16]), media, true
}

// evenPresentSeq waits (2 ms steps, until the capture's own time is up) for FLPR's seq to be even: no copy into
// display.rgba in progress. ok false: no present record, or a copy that never ended in that time.
func evenPresentSeq(fr string, until time.Time, cancelled func() bool) (uint64, float64, bool) {
	for {
		seq, media, ok := presentRecord(fr)
		if !ok {
			return 0, 0, false
		}
		if seq&1 == 0 {
			return seq, media, true
		}
		if cancelled() || captureWaitOver(until) {
			return 0, 0, false
		}
		time.Sleep(2 * time.Millisecond)
	}
}

// preadFull reads len(b) bytes at off, retrying EINTR and short reads; n < len(b) only at end of file.
func preadFull(fd int, b []byte, off int64) (int, error) {
	n := 0
	for n < len(b) {
		k, err := syscall.Pread(fd, b[n:], off+int64(n))
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		if err != nil {
			return n, err
		}
		if k == 0 {
			break
		}
		n += k
	}
	return n, nil
}

// lockPage takes the page's flock without ever blocking past wait (any process that can open the page can hold its lock).
func lockPage(fd int, wait time.Duration) bool {
	end := time.Now().Add(wait)
	for {
		if err := syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err == nil {
			return true
		} else if !errors.Is(err, syscall.EWOULDBLOCK) {
			return false
		}
		if !time.Now().Before(end) {
			return false
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// bumpWant adds 1 to want and returns it, never at or before served: the coherent activity record's (callers never bump
// without one). A page found short, torn or foreign is rewritten from served; a missing page is created. A page another
// writer makes between our look and our create is opened with openRegular's rules and bumped (#2623), and a page we create
// is bumped under its lock like any other, so a writer that opened it first is never written over. ok false: the page
// cannot be written within wait (the capture's own time left: another capture's hold of the lock is a few syscalls, and on a
// starved host those can take longer than any fixed bound shorter than the caller's), so no request was made.
func bumpWant(fr string, served uint64, wait time.Duration) (uint64, bool) {
	path := fr + "/" + demandPage
	for range 3 { // a page made and removed again between each look and create gives up
		fd, err := openRegular(path, syscall.O_RDWR)
		created := false
		if errors.Is(err, syscall.ENOENT) {
			if demandHook != nil {
				demandHook("create")
			}
			fd, err = syscall.Open(path, syscall.O_RDWR|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0o664)
			if errors.Is(err, syscall.EEXIST) {
				continue
			}
			created = true
		}
		if err != nil {
			return 0, false
		}
		return bumpPage(fd, served, created, wait)
	}
	return 0, false
}

// bumpPage is bumpWant on an open page, which it closes. A page we created is written whole (demandPageSize bytes).
func bumpPage(fd int, served uint64, created bool, wait time.Duration) (uint64, bool) {
	defer func() { _ = syscall.Close(fd) }()
	if created && demandHook != nil {
		demandHook("lock")
	}
	if !lockPage(fd, wait) {
		return 0, false
	}
	raw := make([]byte, 32)
	w := [4]uint64{uint64(demandMagic) | 1<<32, 0, 0, 0}
	if n, err := syscall.Pread(fd, raw, 0); err == nil && n == 32 {
		got := [4]uint64{binary.LittleEndian.Uint64(raw[0:]), binary.LittleEndian.Uint64(raw[8:]),
			binary.LittleEndian.Uint64(raw[16:]), binary.LittleEndian.Uint64(raw[24:])}
		if got[0] == w[0] && got[3] == demandCheck(got[0], got[1], got[2]) { //nolint:gosec // G602: got and w are [4]uint64
			w = got
		}
	}
	if !ahead(w[1], served) {
		w[1] = served
	}
	w[1]++
	page := demandBytes(w[1], w[2])
	if created {
		page = append(page, make([]byte, demandPageSize-len(page))...)
	}
	if n, err := syscall.Pwrite(fd, page, 0); err != nil || n != len(page) {
		return 0, false
	}
	return w[1], true //nolint:gosec // G602: w is a [4]uint64
}

// demandHook (tests) runs in bumpWant at "create", after the look found no page and before the create, and at "lock",
// after our create and before the page's lock.
var demandHook func(at string)

// pokeLockWait bounds a wake-up's wait for the page lock: a missed wake-up is tried again capturePoke later.
const pokeLockWait = 50 * time.Millisecond

// pokePage writes the request again (one more wake for DisplayHost). A page that is gone is recreated; one a guest
// corrupted (wrong magic or check word, or a want before ours) is rewritten with our request.
func pokePage(fr string, want uint64) {
	fd, err := openRegular(fr+"/"+demandPage, syscall.O_RDWR)
	if err != nil {
		bumpWant(fr, want-1, pokeLockWait) // gone or replaced: write the same request again
		return
	}
	defer func() { _ = syscall.Close(fd) }()
	if !lockPage(fd, pokeLockWait) {
		return
	}
	raw := make([]byte, 32)
	page := demandBytes(want, 0)
	if n, err := preadFull(fd, raw, 0); err == nil && n == 32 {
		w0, w, beat, chk := binary.LittleEndian.Uint64(raw[0:]), binary.LittleEndian.Uint64(raw[8:]),
			binary.LittleEndian.Uint64(raw[16:]), binary.LittleEndian.Uint64(raw[24:])
		if w0 == uint64(demandMagic)|1<<32 && chk == demandCheck(w0, w, beat) {
			page = demandBytes(want, beat) // a valid page: keep its beat (a lease holder's)
			if ahead(w, want) {
				page = raw // already at or after ours: rewrite unchanged
			}
		}
	}
	_, _ = syscall.Pwrite(fd, page, 0)
}

// awaitFrame requests one fresh frame and waits for an answer to that request: it returns R and the served value seen.
func awaitFrame(fr string, until time.Time, cancelled func() bool) (uint64, uint64, error) {
	t0 := time.Now()
	// A coherent baseline first (VERIFY-1434 F1): a request is never made from an unknown served, since a guest could
	// hide an older answer that would then count.
	seen, err := coherentServed(fr, t0, until, cancelled, "no frame was requested")
	if err != nil {
		return 0, 0, err
	}
	mine, ok := bumpWant(fr, seen, time.Until(until))
	if !ok {
		return 0, 0, unavailable("the device's frame request page cannot be written")
	}
	poke := t0.Add(capturePoke)
	for {
		if s, ok, _ := servedOf(fr); ok && ahead(s, mine) {
			return mine, s, nil
		}
		now := time.Now()
		switch {
		case cancelled():
			return 0, 0, cfail("no-session", "the device control server is stopping; no frame was taken", nil)
		case captureWaitOver(until):
			return 0, 0, cfail("timeout", "DisplayHost did not draw the requested frame in time; no older frame is returned",
				map[string]any{"request": mine})
		}
		if !now.Before(poke) {
			pokePage(fr, mine)
			poke = now.Add(capturePoke)
		}
		time.Sleep(4 * time.Millisecond)
	}
}

// frameRoom keeps copyFrame's buffer for the next frame of this device: a tap looks at several.
var frameRoom = sync.Pool{New: func() any { return new([1 << 20]byte) }}

// copyFrame copies exactly size bytes of fr/name (a guest file: openRegular's rules) into a new sealed, rewound memfd and
// returns it with the bytes' SHA-256. The file must not change while it is read (VERIFY-1436 F2): no byte past size
// (growth) and the same size, mtime, ctime, owner and link count after the copy as before it.
func copyFrame(fr, name string, size int) (int, [32]byte, error) {
	var sum [32]byte
	src, err := openRegular(fr+"/"+name, syscall.O_RDONLY)
	if err != nil {
		return -1, sum, cfail("device-failed", "the frame is not a readable regular file", map[string]any{"why": "frame-file"})
	}
	defer func() { _ = syscall.Close(src) }()
	var before syscall.Stat_t
	if syscall.Fstat(src, &before) != nil || before.Size != int64(size) {
		return -1, sum, cfail("device-failed", "the frame is not the display's size", map[string]any{"want_bytes": size})
	}
	if copyHook != nil {
		copyHook()
	}
	label, _ := syscall.BytePtrFromString("frostline-capture")
	r, _, e := syscall.Syscall(sysMemfdCreate, uintptr(unsafe.Pointer(label)), mfdCloexecSealing, 0)
	if e != 0 {
		return -1, sum, cfail("internal", "no memory file for the frame", nil)
	}
	mfd := int(r)
	fail := func(ce *ctrlError) (int, [32]byte, error) {
		_ = syscall.Close(mfd)
		return -1, sum, ce
	}
	h := sha256.New()
	room := frameRoom.Get().(*[1 << 20]byte) //nolint:forcetypeassert // New makes nothing else
	defer frameRoom.Put(room)
	buf := room[:]
	for off := 0; off < size; {
		n, err := preadFull(src, buf[:min(len(buf), size-off)], int64(off))
		if err != nil || n == 0 {
			return fail(cfail("device-failed", "the frame changed while it was copied", map[string]any{"why": "changed"}))
		}
		if w, err := writeFull(mfd, buf[:n]); err != nil || w != n {
			return fail(cfail("internal", "could not copy the frame", nil))
		}
		h.Write(buf[:n])
		off += n
	}
	var after syscall.Stat_t
	probe := make([]byte, 1)
	if n, err := preadFull(src, probe, int64(size)); err != nil || n != 0 || syscall.Fstat(src, &after) != nil ||
		after.Size != before.Size || after.Mtim != before.Mtim || after.Ctim != before.Ctim || after.Uid != before.Uid ||
		after.Nlink != before.Nlink {
		return fail(cfail("device-failed", "the frame changed while it was copied", map[string]any{"why": "changed"}))
	}
	if _, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(mfd), fAddSeals, sealAll); e != 0 {
		return fail(cfail("internal", "could not seal the frame", nil))
	}
	if _, err := syscall.Seek(mfd, 0, 0); err != nil { // the caller reads from the start
		return fail(cfail("internal", "could not rewind the frame", nil))
	}
	copy(sum[:], h.Sum(nil))
	return mfd, sum, nil
}

// copyHook (tests) runs in copyFrame after the size check, before the copy.
var copyHook func()

// writeFull writes all of b, retrying EINTR and short writes.
func writeFull(fd int, b []byte) (int, error) {
	n := 0
	for n < len(b) {
		k, err := syscall.Write(fd, b[n:])
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		if err != nil {
			return n, err
		}
		n += k
	}
	return n, nil
}

// attachedFD is a descriptor a dispatcher result carries to the reply (sent with SCM_RIGHTS, then closed).
type attachedFD struct{ fd int }

// standingFrame is awaitFrame for a device whose clock the host holds still (frame freeze, a paused take): DisplayHost
// renders at a step only, so a request would wait for a step that nobody is sending. The frame on screen is the screen,
// and nothing is requested: R is the served value of a coherent activity record.
func standingFrame(fr string, until time.Time, cancelled func() bool) (uint64, uint64, error) {
	s, err := coherentServed(fr, time.Now(), until, cancelled, "no frame was taken")
	return s, s, err
}

// coherentServed reads the activity record's served until one read is coherent. A torn read is read again until until (a
// record there but mid-update counts as present); no record at all ends captureNoRecord after t0. what ends the refusal.
func coherentServed(fr string, t0, until time.Time, cancelled func() bool, what string) (uint64, error) {
	for {
		s, rec, torn := servedOf(fr)
		if rec {
			return s, nil
		}
		now := time.Now()
		switch {
		case cancelled():
			return 0, cfail("no-session", "the device control server is stopping; no frame was taken", nil)
		case torn && captureWaitOver(until):
			return 0, unavailable("DisplayHost's activity record never read coherently; " + what)
		case !torn && now.Sub(t0) >= captureNoRecord:
			return 0, cfail("not-found", "DisplayHost has published no activity record (nothing drawn yet)",
				map[string]any{"why": "no-activity-record"})
		}
		time.Sleep(2 * time.Millisecond)
	}
}

// capture is frame.capture on the pinned directory fr of generation gen: a fresh frame, or with held the frame a still
// clock leaves on screen, copied while no raster happened (one retry), with the host receipt.
func (d *ctrlDevice) capture(fr string, gen int, held bool, wait time.Duration, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	until := time.Now().Add(wait)
	if deadline.Before(until) {
		until = deadline
	}
	for attempt := 1; attempt <= 2; attempt++ {
		var req, served uint64
		var err error
		if held {
			req, served, err = standingFrame(fr, until, cancelled)
		} else {
			req, served, err = awaitFrame(fr, until, cancelled)
		}
		if err != nil {
			return nil, err
		}
		// The bracket is DisplayHost's framebuffer seqlock (FLPR, display.present + 0, VERIFY-1434 F2): every copy into
		// display.rgba, by a request, a lease or a free-running raster, makes it odd and then even again. An even seq
		// before the copy and the very same seq after it mean no copy into display.rgba overlapped ours.
		p0, media, ok := evenPresentSeq(fr, until, cancelled)
		if !ok {
			return nil, cfail("device-failed", "DisplayHost publishes no present record to bracket the copy with",
				map[string]any{"why": "no-present-record"})
		}
		if captureHook != nil {
			captureHook(attempt)
		}
		lw, lh := d.screen(fr) // inside the bracket: a fold after this is a copy, and p1 says so
		w, h := int(lw), int(lh)
		size := w * h * 4
		if w <= 0 || h <= 0 || size > captureMaxBytes {
			return nil, cfail("device-failed", "the display size is out of bounds", map[string]any{"why": "display-size"})
		}
		mfd, sum, err := copyFrame(fr, "display.rgba", size)
		if err != nil {
			return nil, err
		}
		p1, ok1 := presentSeq(fr)
		if closedHook != nil {
			closedHook(attempt)
		}
		s1, sok, _ := servedOf(fr)
		if !d.stillLive(fr) {
			_ = syscall.Close(mfd)
			return nil, unavailable("the device is switching generations")
		}
		if !ok1 || p1 != p0 || !sok || !ahead(s1, req) { // a copy into display.rgba (or a lost record) during ours
			_ = syscall.Close(mfd)
			if attempt == 2 {
				return nil, cfail("device-failed", "the frame was redrawn while it was copied", map[string]any{"why": "torn"})
			}
			continue
		}
		var mono syscall.Timespec
		_, _, _ = syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&mono)), 0) // CLOCK_MONOTONIC
		receipt := map[string]any{"kind": captureKind, "lane": "presented", "scale": 0, "device": d.sid, "session": d.key, "epoch": d.log.current(),
			"generation": gen, "request": req, "served": served, "host_unix_ns": time.Now().UnixNano(),
			"host_mono_ns": mono.Nano(), "sha256": hex.EncodeToString(sum[:])}
		if media > 0 { // read with p0, which p1 repeated: the copied frame's own (CTRL-SPEC.md, render_media)
			receipt["render_media"] = media
		}
		return map[string]any{"width": w, "height": h, "format": "rgba8", "bytes": size, "receipt": receipt,
			"fd": attachedFD{mfd}}, nil
	}
	return nil, cfail("internal", "unreachable", nil)
}

// nativeAnswerLimit bounds the native lane's guest-written .json answer.
const nativeAnswerLimit = 4096

// captureNative is frame.capture with native: one render by DisplayHost's native lane (genuine_ca_output.m
// renderNativeShot) at scale (0: the app's), keyed to a host nonce: only frostline-native-shot-<nonce>.json/.bgra count.
// The answer files are guest-written: the .json is strict and bounded, the .bgra the exact size it declares, within the
// device's bounds. Every file of this request is removed afterwards.
func (d *ctrlDevice) captureNative(fr string, gen, scale int, wait time.Duration, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	effective := scale
	if effective == 0 {
		effective = d.appScale // 0: the scale the app sees
	}
	var out map[string]any
	// One native capture at a time per device (VERIFY-1436 F5): the request file is a single name DisplayHost polls, so a
	// second request would replace the first, and a finishing call's cleanup could remove a newer one's request.
	err := d.withLock("native.lock", deadline, cancelled, func() error {
		nonce, err := d.newNonce()
		if err != nil {
			return err
		}
		js := fmt.Sprintf("frostline-native-shot-%d.json", nonce)
		px := fmt.Sprintf("frostline-native-shot-%d.bgra", nonce)
		req := []byte(fmt.Sprintf("%d %d\n", nonce, scale))
		defer func() {
			_ = syscall.Unlink(fr + "/" + js)
			_ = syscall.Unlink(fr + "/" + px)
			if b, err := readCapped(fr+"/frostline-native-shot.req", 64); err == nil && bytes.Equal(b, req) {
				_ = syscall.Unlink(fr + "/frostline-native-shot.req") // still ours: nobody answered it
			}
		}()
		if err := d.beforePublish(fr, deadline, cancelled); err != nil {
			return err
		}
		if err := writeReplace(fr, "frostline-native-shot.req", req); err != nil {
			return cfail("internal", "could not write the native capture request", nil)
		}
		until := time.Now().Add(wait)
		if deadline.Before(until) {
			until = deadline
		}
		var answer map[string]any
		for {
			a, err := receipt(fr+"/"+js, nativeAnswerLimit)
			if err == nil {
				answer = a
				break
			}
			if !errors.Is(err, syscall.ENOENT) { // there, but malformed, linked, oversized or not a file (VERIFY-1436 F3)
				return cfail("device-failed", "the native capture's answer is not a valid answer file",
					map[string]any{"why": "native-answer"})
			}
			if cancelled() {
				return cfail("no-session", "the device control server is stopping; no frame was taken", nil)
			}
			if captureWaitOver(until) {
				return cfail("timeout", "DisplayHost did not answer the native capture in time; no older frame is returned",
					map[string]any{"request": nonce})
			}
			time.Sleep(10 * time.Millisecond)
		}
		if ok, _ := answer["ok"].(bool); !ok {
			return cfail("device-failed", "the device could not render the native frame", map[string]any{"why": "native-error"})
		}
		w, okw := strictDim(answer["w"])
		h, okh := strictDim(answer["h"])
		if !okw || !okh || !d.fitsAScreen(w, h, effective) || w*h*4 > captureMaxBytes {
			return cfail("device-failed", "the native frame's size is out of bounds", map[string]any{"why": "native-size"})
		}
		size := int(w * h * 4)
		mfd, sum, err := copyFrame(fr, px, size)
		if err != nil {
			return err
		}
		if !d.stillLive(fr) { // the generation the answer belongs to is still the live one (F2/F4 bracket)
			_ = syscall.Close(mfd)
			return unavailable("the device is switching generations")
		}
		var mono syscall.Timespec
		_, _, _ = syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&mono)), 0) // CLOCK_MONOTONIC
		out = map[string]any{"width": int(w), "height": int(h), "format": "bgra8", "bytes": size,
			"receipt": map[string]any{"kind": captureKind, "lane": "native", "scale": scale, "device": d.sid, "session": d.key,
				"epoch": d.log.current(), "generation": gen, "request": nonce, "served": nonce, "host_unix_ns": time.Now().UnixNano(),
				"host_mono_ns": mono.Nano(), "sha256": hex.EncodeToString(sum[:])},
			"fd": attachedFD{mfd}}
		return nil
	})
	if err != nil {
		return nil, err
	}
	return out, nil
}

// strictDim is a native answer's dimension: a JSON number that is a whole number from 1 to 1<<20; anything else
// (missing, null, a string, a bool, a fraction, a negative, a huge or non-finite value) is not one (VERIFY-1436 F1).
func strictDim(v any) (int64, bool) {
	f, ok := v.(float64)
	if !ok || f != math.Trunc(f) || f < 1 || f > 1<<20 {
		return 0, false
	}
	return int64(f), true
}

// nonceMax: native capture nonces are 53-bit (exact as a JSON number), never 0.
const nonceMax = 1<<53 - 1

// nonceRead is the nonce source (crypto/rand; tests replace it).
var nonceRead = rand.Read

// newNonce draws a native capture nonce never used before by this server (VERIFY-1436 F6): 53 random bits, tracked for
// the server's epoch; a full record refuses with busy.
func (d *ctrlDevice) newNonce() (int64, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.nonces == nil {
		d.nonces = map[int64]struct{}{}
	}
	if len(d.nonces) >= ridMaxIDs {
		return 0, cfail("busy", "this server has issued its maximum of native capture nonces", nil)
	}
	for range 16 {
		var b [8]byte
		if _, err := nonceRead(b[:]); err != nil {
			return 0, cfail("internal", "no nonce for the native capture", nil)
		}
		n := int64(binary.LittleEndian.Uint64(b[:]) & nonceMax)
		if _, used := d.nonces[n]; n == 0 || used {
			continue
		}
		d.nonces[n] = struct{}{}
		return n, nil
	}
	return 0, cfail("internal", "no fresh nonce for the native capture", nil)
}

// readCapped reads a regular file of at most limit bytes (no link, never blocking).
func readCapped(path string, limit int) ([]byte, error) {
	fd, err := openRegular(path, syscall.O_RDONLY)
	if err != nil {
		return nil, err
	}
	defer func() { _ = syscall.Close(fd) }()
	buf := make([]byte, limit+1)
	n, err := preadFull(fd, buf, 0) // EINTR and short reads retried (F4)
	if err != nil || n > limit {
		return nil, errors.New("unreadable or too large")
	}
	return buf[:n], nil
}
