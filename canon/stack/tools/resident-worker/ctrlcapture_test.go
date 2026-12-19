package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"io"
	"math"
	"net"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// displayHost simulates DisplayHost's demand side as genuine_ca_output.m does it: display.present is one page updated in
// place (FLPR at +0, the activity record at +192, the request stats at +256), and each frame is copied into display.rgba
// in place inside FLPR's seqlock (odd before the copy, even after). It answers each new want in display.demand by drawing
// a frame whose every byte is the request number's low byte, then publishing served = want - lag.
type displayHost struct {
	frames   string
	size     atomic.Int64
	lag      atomic.Uint64
	rendered atomic.Uint64
	silent   atomic.Bool
	noDraw   atomic.Bool   // answer without drawing (the frame file is whatever the test put there)
	tornAct  atomic.Bool   // keep the activity record's seq odd (a writer stuck mid-update)
	prSeq    atomic.Uint64 // FLPR's seq
	noPR     atomic.Bool   // publish no FLPR (an older DisplayHost)
	media    atomic.Uint64 // FLPR's render_media, as float64 bits (0: none said)
	ownMedia atomic.Bool   // each raster says its own render time, from its pixels: 1000 + the first byte (ownMedia)
	mu       sync.Mutex    // one writer of display.present at a time
	stop     chan struct{}
	wg       sync.WaitGroup
}

func startDisplayHost(t *testing.T, frames string, size int) *displayHost {
	t.Helper()
	d := &displayHost{frames: frames, stop: make(chan struct{})}
	d.size.Store(int64(size))
	_ = os.WriteFile(filepath.Join(frames, "display.present"), make([]byte, 4096), 0o600)
	_ = os.WriteFile(filepath.Join(frames, "display.rgba"), make([]byte, size), 0o600)
	d.prSeq.Store(2)
	d.writePR()
	d.publish(0)
	d.wg.Add(1)
	go func() {
		defer d.wg.Done()
		var last uint64
		for {
			select {
			case <-d.stop:
				return
			case <-time.After(2 * time.Millisecond):
			}
			b, err := os.ReadFile(filepath.Join(frames, demandPage))
			if err != nil || len(b) < 32 || d.silent.Load() {
				continue
			}
			w0, want, beat, chk := binary.LittleEndian.Uint64(b[0:]), binary.LittleEndian.Uint64(b[8:]),
				binary.LittleEndian.Uint64(b[16:]), binary.LittleEndian.Uint64(b[24:])
			if chk != demandCheck(w0, want, beat) || want == last {
				continue
			}
			last = want
			if !d.noDraw.Load() {
				d.draw(byte(want))
			}
			d.publish(want - d.lag.Load())
		}
	}()
	t.Cleanup(func() { close(d.stop); d.wg.Wait() })
	return d
}

func (d *displayHost) pwritePresent(b []byte, off int64) {
	f, err := os.OpenFile(filepath.Join(d.frames, "display.present"), os.O_RDWR, 0)
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	_, _ = f.WriteAt(b, off)
}

func (d *displayHost) writePR() {
	if d.noPR.Load() {
		return
	}
	b := make([]byte, 40)
	binary.LittleEndian.PutUint32(b[0:], presentMagic)
	binary.LittleEndian.PutUint32(b[4:], 1)
	binary.LittleEndian.PutUint64(b[8:], d.prSeq.Load())
	binary.LittleEndian.PutUint64(b[32:], d.media.Load())
	d.pwritePresent(b, 0)
}

// raster copies a frame into display.rgba in place inside FLPR's seqlock (DisplayHost's withLease copy).
func (d *displayHost) raster(frame []byte) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.prSeq.Add(1) // odd: a copy is in progress
	if d.ownMedia.Load() {
		d.media.Store(math.Float64bits(ownMedia(frame[0]))) // DisplayHost writes render_media inside the odd window
	}
	d.writePR()
	if f, err := os.OpenFile(filepath.Join(d.frames, "display.rgba"), os.O_RDWR, 0); err == nil {
		_, _ = f.WriteAt(frame, 0)
		_ = f.Close()
	}
	d.prSeq.Add(1) // even again
	d.writePR()
	d.rendered.Add(1)
}

// ownMedia is the render time a frame whose first byte is v says it was rendered at (displayHost.ownMedia).
func ownMedia(v byte) float64 { return 1000 + float64(v) }

func (d *displayHost) draw(v byte) { d.raster(bytes.Repeat([]byte{v}, int(d.size.Load()))) }

func (d *displayHost) publish(served uint64) {
	d.mu.Lock()
	defer d.mu.Unlock()
	act := make([]byte, actSize)
	binary.LittleEndian.PutUint32(act[0:], actMagic)
	binary.LittleEndian.PutUint32(act[4:], 1)
	seq := uint64(2)
	if d.tornAct.Load() {
		seq = 3
	}
	binary.LittleEndian.PutUint64(act[8:], seq)
	binary.LittleEndian.PutUint64(act[48:], served)
	d.pwritePresent(act, actOffset)
	st := make([]byte, 24)
	binary.LittleEndian.PutUint32(st[0:], statsMagic)
	binary.LittleEndian.PutUint32(st[4:], 1)
	binary.LittleEndian.PutUint64(st[8:], 2)
	binary.LittleEndian.PutUint64(st[16:], d.rendered.Load())
	d.pwritePresent(st, statsOffset)
}

// captureCall sends a v2 frame.capture on the fixture's shared connection and returns the reply and any descriptor.
func captureCall(t *testing.T, f *fixture, id int, params map[string]any) (map[string]any, int) {
	t.Helper()
	return captureCallWithin(t, f, id, params, 10*time.Second)
}

// captureCallWithin is captureCall with the client's own deadline for the whole round trip: nil when it passes.
func captureCallWithin(t *testing.T, f *fixture, id int, params map[string]any, within time.Duration) (map[string]any, int) {
	t.Helper()
	b, err := frame(map[string]any{"jsonrpc": "2.0", "id": id, "method": "frame.capture", "params": params, "v": 2}, ctrlMaxRequest)
	if err != nil {
		t.Fatal(err)
	}
	if f.conn == nil {
		f.conn = f.dial(t)
	}
	c := f.conn.(*net.UnixConn)
	_ = c.SetDeadline(time.Now().Add(within))
	if _, err := c.Write(b); err != nil {
		return nil, -1
	}
	hdr := make([]byte, 4)
	oob := make([]byte, syscall.CmsgSpace(4*4))
	n, oobn, _, _, err := c.ReadMsgUnix(hdr[:1], oob)
	if err != nil || n != 1 {
		return nil, -1
	}
	fd := -1
	if msgs, _ := syscall.ParseSocketControlMessage(oob[:oobn]); len(msgs) == 1 {
		if fds, _ := syscall.ParseUnixRights(&msgs[0]); len(fds) == 1 {
			fd = fds[0]
		}
	}
	if _, err := io.ReadFull(c, hdr[1:]); err != nil {
		return nil, fd
	}
	body := make([]byte, binary.BigEndian.Uint32(hdr))
	if _, err := io.ReadFull(c, body); err != nil {
		return nil, fd
	}
	var out map[string]any
	_ = json.Unmarshal(body, &out)
	return out, fd
}

func capParams(t *testing.T, f *fixture, ms int) map[string]any {
	t.Helper()
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	return map[string]any{"epoch": r["epoch"], "generation": r["generation"], "timeout_ms": ms}
}

func openFDs(t *testing.T) int {
	ents, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Fatal(err)
	}
	return len(ents)
}

func TestCaptureReturnsAFreshSealedFrameWithItsReceipt(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	size := 402 * 874 * 4
	startDisplayHost(t, f.frames, size)
	p := capParams(t, f, 2000)
	r, fd := captureCall(t, f, 2, p)
	res, ok := r["result"].(map[string]any)
	if !ok || fd < 0 {
		t.Fatalf("%v fd=%d", r, fd)
	}
	defer func() { _ = syscall.Close(fd) }()
	rc := res["receipt"].(map[string]any)
	if res["bytes"] != float64(size) || res["format"] != "rgba8" || rc["kind"] != captureKind || rc["lane"] != "presented" ||
		rc["scale"] != 0.0 || rc["epoch"] != p["epoch"] ||
		rc["generation"] != p["generation"] || rc["device"] != "test" || rc["session"] != f.key {
		t.Fatalf("%v", res)
	}
	if seals, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), fGetSeals, 0); e != 0 || seals&sealAll != sealAll {
		t.Fatalf("the frame descriptor is not sealed (%x)", seals)
	}
	dup, err := syscall.Dup(fd)
	if err != nil {
		t.Fatal(err)
	}
	file := os.NewFile(uintptr(dup), "frame")
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(file)
	if err != nil || len(data) != size {
		t.Fatalf("%d bytes, %v", len(data), err)
	}
	sum := sha256.Sum256(data)
	if hex.EncodeToString(sum[:]) != rc["sha256"] {
		t.Fatal("the receipt's hash is not the delivered bytes'")
	}
	req := uint64(rc["request"].(float64))
	if data[0] != byte(req) || !ahead(uint64(rc["served"].(float64)), req) {
		t.Fatalf("the frame is not the one drawn for request %d (byte %d)", req, data[0])
	}
}

// The receipt says when DisplayHost rendered the copied frame (FLPR's render_media, read inside the copy's bracket), and only
// as a sane number: none, NaN, infinite, negative and past a century of uptime all leave it out.
func TestTheReceiptSaysWhenTheCopiedFrameWasRendered(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	size := 402 * 874 * 4
	d := startDisplayHost(t, f.frames, size)
	p := capParams(t, f, 2000)
	for i, c := range []struct {
		media float64
		want  any
	}{{716.25, 716.25}, {0, nil}, {math.NaN(), nil}, {math.Inf(1), nil}, {-3, nil}, {4e9, nil}} {
		d.media.Store(math.Float64bits(c.media))
		d.mu.Lock()
		d.writePR()
		d.mu.Unlock()
		r, fd := captureCall(t, f, 2+i, p)
		res, ok := r["result"].(map[string]any)
		if !ok || fd < 0 {
			t.Fatalf("%v: %v fd=%d", c.media, r, fd)
		}
		_ = syscall.Close(fd)
		if got := res["receipt"].(map[string]any)["render_media"]; got != c.want {
			t.Fatalf("render_media %v: receipt says %v", c.media, got)
		}
	}
}

// SEC-3460 F2: the receipt's render_media is the copied frame's own, read inside the copy's bracket: never one read before
// the frame was requested, nor one read after the bracket closed, when a later raster may have written its own. Each fake
// raster writes a render time made from its own pixels, so a receipt that pairs a frame with another frame's time shows.
func TestTheRenderTimeIsTheCopiedFramesOwn(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	size := 402 * 874 * 4
	d := startDisplayHost(t, f.frames, size)
	d.ownMedia.Store(true)
	defer func() { captureHook, closedHook = nil, nil }()
	p, id := capParams(t, f, 2000), 1
	check := func(what string, mayTear bool) bool {
		t.Helper()
		id++
		r, fd := captureCall(t, f, id, p)
		res, ok := r["result"].(map[string]any)
		if !ok || fd < 0 {
			if e, refused := r["error"].(map[string]any); mayTear && refused && e["code"] == "device-failed" {
				if why := e["data"].(map[string]any)["why"]; why == "torn" || why == "changed" { // redrawn while copied
					return false
				}
			}
			t.Fatalf("%s: %v fd=%d", what, r, fd)
		}
		first := make([]byte, 1)
		_, err := syscall.Pread(fd, first, 0)
		_ = syscall.Close(fd)
		if err != nil {
			t.Fatal(err)
		}
		if got := res["receipt"].(map[string]any)["render_media"]; got != ownMedia(first[0]) {
			t.Fatalf("%s: frame %d has render_media %v, its own is %v", what, first[0], got, ownMedia(first[0]))
		}
		return true
	}
	for i := 0; i < 3; i++ { // the time before the frame was asked for is the last frame's
		check("a requested frame", false)
	}
	captureHook = func(attempt int) { // a raster inside the bracket: the copy is redone, with the new frame's time
		if attempt == 1 {
			d.raster(bytes.Repeat([]byte{0xee}, size))
		}
	}
	check("a copy redone", false)
	captureHook = nil
	closedHook = func(attempt int) { d.raster(bytes.Repeat([]byte{0xdd}, size)) } // after the bracket: not the copy's
	check("a raster after the bracket closed", false)
	closedHook = nil
	stop := make(chan struct{})
	done := make(chan struct{})
	go func() { // a free-running raster: whatever is delivered carries its own time
		defer close(done)
		for v := byte(1); ; v++ {
			select {
			case <-stop:
				return
			case <-time.After(3 * time.Millisecond):
			}
			d.raster(bytes.Repeat([]byte{v | 0x80}, size))
		}
	}()
	delivered := 0
	for i := 0; i < 20; i++ { // a copy that a raster overlapped is refused; one delivered is the copied frame's own
		if check("a frame under a running raster", true) {
			delivered++
		}
	}
	close(stop)
	<-done
	t.Logf("%d of 20 delivered under a running raster", delivered)
}

// Freshness: an answer to an older request is never taken for this one; no older pixels are returned.
func TestCaptureNeverReturnsAnOlderFrame(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.lag.Store(1) // DisplayHost answers, but only the previous request
	r, fd := captureCall(t, f, 2, capParams(t, f, 300))
	if fd >= 0 {
		_ = syscall.Close(fd)
		t.Fatal("a descriptor came with a refusal")
	}
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "timeout" {
		t.Fatal(r)
	}
}

func TestCaptureWithoutAnActivityRecordIsNotFound(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	start := time.Now()
	r, fd := captureCall(t, f, 2, capParams(t, f, 3000))
	if fd >= 0 || time.Since(start) > 2*time.Second {
		t.Fatalf("fd=%d after %v", fd, time.Since(start))
	}
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "not-found" {
		t.Fatal(r)
	}
}

func TestCaptureIsFencedBeforeAnyRequest(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	p := capParams(t, f, 500)
	for i, bad := range []map[string]any{
		{"epoch": "0123456789abcdef0123456789abcdef", "generation": p["generation"], "timeout_ms": 500},
		{"epoch": p["epoch"], "generation": p["generation"].(float64) + 1, "timeout_ms": 500},
	} {
		r, fd := captureCall(t, f, i+2, bad)
		if fd >= 0 {
			t.Fatal("a refused capture carried a descriptor")
		}
		if e, ok := r["error"].(map[string]any); !ok || (e["code"] != "stale-epoch" && e["code"] != "stale-session") {
			t.Fatal(r)
		}
	}
	if _, err := os.Stat(filepath.Join(f.frames, demandPage)); err == nil {
		t.Fatal("a fenced-off capture requested a frame")
	}
	// version 1 has no frame.capture
	b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "frame.capture", "params": p}, ctrlMaxRequest)
	if r := rawCall(t, f.dial(t), b); r != nil {
		t.Fatalf("v1 frame.capture answered: %v", r)
	}
}

func TestCaptureRefusesAFrameOfTheWrongSizeOrKind(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4-4) // one pixel short
	for i, setup := range []func(){
		func() {},
		func() { dh.size.Store(402*874*4 + 4) }, // one pixel long: never truncated into a "valid" frame
		func() { // a FIFO in the frame's place: never waited on
			dh.noDraw.Store(true)
			_ = os.Remove(filepath.Join(f.frames, "display.rgba"))
			_ = syscall.Mkfifo(filepath.Join(f.frames, "display.rgba"), 0o600)
		},
	} {
		setup()
		start := time.Now()
		r, fd := captureCall(t, f, i+2, capParams(t, f, 2000))
		if fd >= 0 || time.Since(start) > 3*time.Second {
			t.Fatalf("case %d: fd=%d after %v", i, fd, time.Since(start))
		}
		if e, ok := r["error"].(map[string]any); !ok || e["code"] != "device-failed" {
			t.Fatalf("case %d: %v", i, r)
		}
		f.conn = nil // a new connection per case (ids restart)
	}
}

// Nothing here is decided by the host's load: the capture's waits for the fake DisplayHost (a frame for each request, a copy
// to end) are held open by captureWaitOver until it has answered, and the connection's idle timeout and the client's
// deadline are hang guards of minutes. Only the overlapped copies decide the answers.
func TestATornCopyIsRetriedOnceThenRefused(t *testing.T) {
	const guard = 2 * time.Minute
	hang := time.Now().Add(guard)
	oldOver, oldIdle := captureWaitOver, ctrlIdleTimeout
	t.Cleanup(func() { captureWaitOver, ctrlIdleTimeout = oldOver, oldIdle }) // runs after the fixture's server has stopped
	captureWaitOver = func(time.Time) bool { return !time.Now().Before(hang) }
	ctrlIdleTimeout = guard
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	defer func() { captureHook = nil }()
	captureHook = func(attempt int) {
		if attempt == 1 {
			dh.raster(bytes.Repeat([]byte{0xee}, 402*874*4)) // a lease's raster during the first copy (no request answered)
		}
	}
	p := capParams(t, f, 2000)
	r, fd := captureCallWithin(t, f, 2, p, guard)
	if fd < 0 || r["result"] == nil {
		t.Fatalf("the retry did not deliver: %v", r)
	}
	_ = syscall.Close(fd)
	captureHook = func(int) { dh.raster(bytes.Repeat([]byte{0xee}, 402*874*4)) } // every copy overlapped
	r, fd = captureCallWithin(t, f, 3, p, guard)
	if fd >= 0 {
		t.Fatal("a torn frame was delivered")
	}
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "device-failed" || e["data"].(map[string]any)["why"] != "torn" {
		t.Fatal(r)
	}
}

// A page a guest wrote garbage into is rewritten from served, so the new request is always after served.
func TestAForeignPageIsRewrittenFromServed(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.silent.Store(true)
	dh.publish(41)
	// a well-formed header with a far-ahead want and a wrong check word: not DisplayHost's page, so never trusted
	page := make([]byte, 4096)
	binary.LittleEndian.PutUint64(page[0:], uint64(demandMagic)|1<<32)
	binary.LittleEndian.PutUint64(page[8:], 1000)
	binary.LittleEndian.PutUint64(page[24:], 12345)
	_ = os.WriteFile(filepath.Join(f.frames, demandPage), page, 0o664)
	dh.silent.Store(false)
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	if fd < 0 {
		t.Fatal(r)
	}
	_ = syscall.Close(fd)
	if req := r["result"].(map[string]any)["receipt"].(map[string]any)["request"].(float64); req != 42 {
		t.Fatalf("request %v, want served+1 = 42", req)
	}
}

func TestCaptureLeaksNoDescriptors(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	startDisplayHost(t, f.frames, 402*874*4)
	p := capParams(t, f, 2000)
	before := openFDs(t)
	for i := range 20 {
		_, fd := captureCall(t, f, i+2, p)
		if fd >= 0 {
			_ = syscall.Close(fd)
		}
	}
	time.Sleep(50 * time.Millisecond)
	if after := openFDs(t); after > before+2 {
		t.Fatalf("descriptors grew from %d to %d over 20 captures", before, after)
	}
}

// A device whose clock is held renders at a step only: with held, the standing frame is copied and nothing is requested.
func TestCaptureOfAHeldClockCopiesTheStandingFrame(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	size := 402 * 874 * 4
	dh := startDisplayHost(t, f.frames, size)
	dh.draw(0x5a)
	dh.publish(7)
	dh.silent.Store(true) // no step: no request would ever be answered
	p := capParams(t, f, 2000)
	p["held"] = true
	r, fd := captureCall(t, f, 2, p)
	res, ok := r["result"].(map[string]any)
	if !ok || fd < 0 {
		t.Fatalf("%v fd=%d", r, fd)
	}
	file := os.NewFile(uintptr(fd), "frame")
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(file)
	if err != nil || len(data) != size || data[0] != 0x5a || data[size-1] != 0x5a {
		t.Fatalf("%d bytes, %v", len(data), err)
	}
	rc := res["receipt"].(map[string]any)
	if rc["request"] != 7.0 || rc["served"] != 7.0 || rc["lane"] != "presented" {
		t.Fatalf("%v", rc)
	}
	if _, err := os.Stat(filepath.Join(f.frames, demandPage)); err == nil {
		t.Fatal("a held capture requested a frame")
	}
	// only true, and never with the native lane
	for i, bad := range []map[string]any{{"held": false}, {"held": "true"}, {"held": true, "native": map[string]any{"scale": 0}}} {
		q := map[string]any{"epoch": p["epoch"], "generation": p["generation"], "timeout_ms": 500}
		for k, v := range bad {
			q[k] = v
		}
		r, fd := captureCall(t, f, i+3, q)
		if _, ok := r["result"]; ok || fd >= 0 {
			t.Fatalf("%v was served: %v fd=%d", bad, r, fd)
		}
	}
}
