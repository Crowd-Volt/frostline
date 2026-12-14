package main

// VERIFY-1436 regression tests for the native lane: each fails when its fix is reverted.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

func okAnswer(w, h int) func(n, s int) (map[string]any, []byte, int) {
	return func(n, s int) (map[string]any, []byte, int) {
		return map[string]any{"ok": true, "w": w, "h": h}, bytes.Repeat([]byte{1, 2, 3, 255}, w*h), n
	}
}

// F1: w and h are strict whole numbers within points x the REQUESTED scale; anything else is native-size.
// The fake host answers these with no pixel file: the worker refuses on the answer's numbers before it opens the pixels, and a
// worker that stopped refusing still fails here (it finds no frame, which is not native-size). The fake used to write 12.6 MB of
// pixels per case between taking the request and answering, inside the capture's 2 s, and a starved check runner did not
// answer "3x for a 1" in time (a timeout instead of native-size, 12-07).
func TestNativeDimensionsAreStrictAndBoundByTheRequestedScale(t *testing.T) {
	bad := map[string]map[string]any{
		"missing w":  {"ok": true, "h": 874},
		"zero":       {"ok": true, "w": 0, "h": 874},
		"negative":   {"ok": true, "w": -1, "h": -1},
		"fraction":   {"ok": true, "w": 402.5, "h": 874},
		"string":     {"ok": true, "w": "402", "h": 874},
		"bool":       {"ok": true, "w": true, "h": 874},
		"null":       {"ok": true, "w": nil, "h": 874},
		"huge":       {"ok": true, "w": 1e20, "h": 1},
		"3x for a 1": {"ok": true, "w": 1206, "h": 2622}, // scale 1 requested: 402 x 874 is the bound
	}
	for name, js := range bad {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			nh := startNativeHost(t, f.frames, func(n, s int) (map[string]any, []byte, int) {
				return js, nil, n
			})
			r, fd := captureCall(t, f, 2, nativeParams(t, f, 1, answerMs))
			capErr(t, r, fd, "device-failed", "native-size")
			noNativeFiles(t, f.frames, <-nh.seen)
		})
	}
	// scale 0 is the app's scale (3 here): a 3x answer is in bounds. The screen is 4 x 8 points, so the fake host writes 1,152
	// bytes of pixels inside the capture's wait: 12.6 MB for 402 x 874 at 3x did not reach the worker within the 3 s on a starved
	// check runner ("DisplayHost did not answer the native capture in time", 12-10).
	f := newFixture(t)
	f.startScreen(t, 4, 8)
	startNativeHost(t, f.frames, okAnswer(12, 24))
	r, fd := captureCall(t, f, 2, nativeParams(t, f, 0, answerMs))
	if fd < 0 {
		t.Fatalf("scale 0 (the app's 3x) refused: %v", r)
	}
	_ = syscall.Close(fd)
}

// F3: an answer file that is there but not a valid answer ends the call at once as device-failed, never a timeout.
//
// "At once" is counted in the capture's own wait checks, not in wall time: captureWaitOver holds the wait open until the fake
// host has planted the file, and after that counts the checks. The check that first sees the plant may come just before the
// read that finds the file; any later check means the wait went on with a bad answer there (the real clock decides it then,
// at the 3 s timeout). The connection's idle timeout and the client's deadline are hang guards of minutes.
func TestABadNativeAnswerFileFailsFast(t *testing.T) {
	const guard = 2 * time.Minute
	cases := map[string]func(path string){
		"duplicate keys": func(p string) { _ = os.WriteFile(p, []byte(`{"ok":false,"ok":true,"w":402,"h":874}`), 0o600) },
		"malformed":      func(p string) { _ = os.WriteFile(p, []byte(`{"ok":true,`), 0o600) },
		"oversized":      func(p string) { _ = os.WriteFile(p, bytes.Repeat([]byte(" "), nativeAnswerLimit+1), 0o600) },
		"symlink": func(p string) {
			_ = os.WriteFile(p+".target", []byte(`{"ok":true,"w":402,"h":874}`), 0o600)
			_ = os.Symlink(p+".target", p)
		},
		"fifo": func(p string) { _ = syscall.Mkfifo(p, 0o600) },
	}
	oldOver, oldIdle := captureWaitOver, ctrlIdleTimeout
	t.Cleanup(func() { captureWaitOver, ctrlIdleTimeout = oldOver, oldIdle }) // runs after every case's server has stopped
	ctrlIdleTimeout = guard
	for name, plant := range cases {
		t.Run(name, func(t *testing.T) {
			var planted atomic.Bool
			var after atomic.Int64 // wait checks made once the file was there
			hang := time.Now().Add(guard)
			captureWaitOver = func(until time.Time) bool {
				if !planted.Load() {
					return !time.Now().Before(hang)
				}
				after.Add(1)
				return oldOver(until)
			}
			f := newFixture(t)
			f.start(t)
			startNativeHost(t, f.frames, func(n, s int) (map[string]any, []byte, int) {
				plant(filepath.Join(f.frames, fmt.Sprintf("frostline-native-shot-%d.json", n)))
				planted.Store(true)
				return nil, nil, n
			})
			r, fd := captureCallWithin(t, f, 2, nativeParams(t, f, 1, 3000), guard)
			capErr(t, r, fd, "device-failed", "native-answer")
			if n := after.Load(); n > 1 {
				t.Fatalf("the wait was checked %d times after the bad answer was there: a bad answer must not wait for the timeout", n)
			}
		})
	}
}

// F4: a linked .bgra is refused; a relaunch during the native copy is unavailable.
func TestNativeFramesFollowTheGuestReadRules(t *testing.T) {
	for name, mk := range map[string]func(src, dst string){"symlink": func(s, d string) { _ = os.Symlink(s, d) }, "hardlink": func(s, d string) { _ = os.Link(s, d) }} {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			startNativeHost(t, f.frames, func(n, s int) (map[string]any, []byte, int) {
				src := filepath.Join(f.frames, "elsewhere")
				_ = os.WriteFile(src, bytes.Repeat([]byte{1}, 402*874*4), 0o600)
				mk(src, filepath.Join(f.frames, fmt.Sprintf("frostline-native-shot-%d.bgra", n)))
				return map[string]any{"ok": true, "w": 402, "h": 874}, nil, n
			})
			r, fd := captureCall(t, f, 2, nativeParams(t, f, 1, answerMs))
			capErr(t, r, fd, "device-failed", "frame-file")
		})
	}
	f := newFixture(t)
	f.start(t)
	startNativeHost(t, f.frames, okAnswer(402, 874))
	defer func() { copyHook = nil }()
	copyHook = func() { copyHook = nil; relaunch(t, f) }
	r, fd := captureCall(t, f, 2, nativeParams(t, f, 1, answerMs))
	capErr(t, r, fd, "unavailable", "")
}

// F5: concurrent native captures on one device are serialized: both get their own answer.
func TestConcurrentNativeCapturesAreSerialized(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	startNativeHost(t, f.frames, okAnswer(402, 874))
	p := nativeParams(t, f, 1, answerMs)
	var wg sync.WaitGroup
	results := make([]bool, 2)
	for i := range 2 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			g := &fixture{state: f.state, frames: f.frames, key: f.key}
			b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "frame.capture", "params": p, "v": 2}, ctrlMaxRequest)
			g.conn = f.dial(t)
			_ = b
			r, fd := captureCall(t, g, 1, p)
			if fd >= 0 {
				_ = syscall.Close(fd)
				results[i] = true
			} else {
				t.Logf("capture %d: %v", i, r)
			}
		}()
	}
	wg.Wait()
	if !results[0] || !results[1] {
		t.Fatalf("concurrent native captures: %v", results)
	}
}

// F6: nonces are 53-bit, never forced odd, and never repeat on one server.
func TestNativeNoncesAre53BitAndUnique(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	seen := map[int64]bool{}
	even := 0
	for range 5000 {
		n, err := f.dev.newNonce()
		if err != nil || n <= 0 || n > nonceMax || seen[n] {
			t.Fatalf("nonce %d (%v)", n, err)
		}
		seen[n] = true
		if n%2 == 0 {
			even++
		}
	}
	if even == 0 {
		t.Fatal("no even nonce in 5000: a bit is forced")
	}
	// a source that repeats is never allowed to repeat a nonce
	oldNonceRead := nonceRead
	t.Cleanup(func() { nonceRead = oldNonceRead })
	calls := 0
	nonceRead = func(b []byte) (int, error) {
		calls++
		v := uint64(7)
		if calls > 3 {
			v = uint64(8 + calls)
		}
		binary.LittleEndian.PutUint64(b, v)
		return 8, nil
	}
	a, _ := f.dev.newNonce()
	b, _ := f.dev.newNonce()
	if a != 7 || b == 7 {
		t.Fatalf("a repeated draw was issued twice: %d %d", a, b)
	}
}

func TestNativeLaneIsFencedSealedAndLeakFree(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	startNativeHost(t, f.frames, okAnswer(402, 874))
	p := nativeParams(t, f, 1, answerMs)
	q := map[string]any{"epoch": "0123456789abcdef0123456789abcdef", "generation": p["generation"], "timeout_ms": 500,
		"native": map[string]any{"scale": 1}}
	r, fd := captureCall(t, f, 2, q)
	capErr(t, r, fd, "stale-epoch", "")
	r, fd = captureCall(t, f, 3, p)
	if fd < 0 {
		t.Fatal(r)
	}
	if seals, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), fGetSeals, 0); e != 0 || seals&sealAll != sealAll {
		t.Fatalf("native frame not sealed (%x)", seals)
	}
	_ = syscall.Close(fd)
	before := openFDs(t)
	for i := range 10 {
		if _, fd := captureCall(t, f, i+4, p); fd >= 0 {
			_ = syscall.Close(fd)
		}
	}
	time.Sleep(50 * time.Millisecond)
	if after := openFDs(t); after > before+2 {
		t.Fatalf("descriptors grew from %d to %d", before, after)
	}
	_ = json.Marshal
}
