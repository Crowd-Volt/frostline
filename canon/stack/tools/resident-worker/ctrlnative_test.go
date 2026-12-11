package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// nativeHost simulates DisplayHost's native render lane: it answers frostline-native-shot.req ("N S") with
// frostline-native-shot-<N>.json and .bgra. answer decides what it writes (nil: nothing).
type nativeHost struct {
	answer func(nonce, scale int) (js map[string]any, bgra []byte, forNonce int)
	stop   chan struct{}
	wg     sync.WaitGroup
	seen   chan int
}

func startNativeHost(t *testing.T, frames string, answer func(nonce, scale int) (map[string]any, []byte, int)) *nativeHost {
	t.Helper()
	h := &nativeHost{answer: answer, stop: make(chan struct{}), seen: make(chan int, 16)}
	h.wg.Add(1)
	go func() {
		defer h.wg.Done()
		done := map[int]bool{}
		for {
			select {
			case <-h.stop:
				return
			case <-time.After(2 * time.Millisecond):
			}
			b, err := os.ReadFile(filepath.Join(frames, "frostline-native-shot.req"))
			if err != nil {
				continue
			}
			parts := strings.Fields(string(b))
			if len(parts) != 2 {
				continue
			}
			nonce, _ := strconv.Atoi(parts[0])
			scale, _ := strconv.Atoi(parts[1])
			if done[nonce] {
				continue
			}
			done[nonce] = true
			h.seen <- nonce
			_ = os.Remove(filepath.Join(frames, "frostline-native-shot.req")) // DisplayHost takes the request
			js, px, n := answer(nonce, scale)
			if js == nil {
				continue
			}
			if px != nil {
				_ = os.WriteFile(filepath.Join(frames, fmt.Sprintf("frostline-native-shot-%d.bgra", n)), px, 0o600)
			}
			b, _ = json.Marshal(js)
			tmp := filepath.Join(frames, ".native.tmp")
			_ = os.WriteFile(tmp, b, 0o600)
			_ = os.Rename(tmp, filepath.Join(frames, fmt.Sprintf("frostline-native-shot-%d.json", n)))
		}
	}()
	t.Cleanup(func() { close(h.stop); h.wg.Wait() })
	return h
}

// answerMs is the capture's wait in a test that waits for the fake DisplayHost's answer, not for the timeout: the longest the
// protocol takes (frame.capture's timeout_ms is at most 5000). The answer ends the call as soon as it comes, so a passing test
// does not wait longer; only an answer that never comes does. 2000 ms was not enough on a starved check runner, even for an
// answer with no pixels to write (12-10, "fraction": "DisplayHost did not answer the native capture in time").
const answerMs = 5000

func nativeParams(t *testing.T, f *fixture, scale, ms int) map[string]any {
	p := capParams(t, f, ms)
	p["native"] = map[string]any{"scale": scale}
	return p
}

func noNativeFiles(t *testing.T, frames string, nonce int) {
	t.Helper()
	for _, n := range []string{"frostline-native-shot.req", fmt.Sprintf("frostline-native-shot-%d.json", nonce),
		fmt.Sprintf("frostline-native-shot-%d.bgra", nonce)} {
		if _, err := os.Lstat(filepath.Join(frames, n)); err == nil {
			t.Fatalf("%s was left behind", n)
		}
	}
}

func TestNativeCaptureReturnsTheRenderForItsNonce(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	w, h := 804, 1748 // scale 2 of 402x874
	px := bytes.Repeat([]byte{1, 2, 3, 255}, w*h)
	nh := startNativeHost(t, f.frames, func(n, s int) (map[string]any, []byte, int) {
		return map[string]any{"ok": true, "w": w, "h": h}, px, n
	})
	r, fd := captureCall(t, f, 2, nativeParams(t, f, 2, answerMs))
	res, ok := r["result"].(map[string]any)
	if !ok || fd < 0 {
		t.Fatalf("%v fd=%d", r, fd)
	}
	defer func() { _ = syscall.Close(fd) }()
	nonce := <-nh.seen
	rc := res["receipt"].(map[string]any)
	if res["format"] != "bgra8" || res["width"] != float64(w) || rc["lane"] != "native" || rc["scale"] != 2.0 ||
		rc["request"] != float64(nonce) || rc["served"] != float64(nonce) {
		t.Fatalf("%v", res)
	}
	data, _ := io.ReadAll(os.NewFile(uintptr(must(syscall.Dup(fd))), "frame"))
	sum := sha256.Sum256(data)
	if !bytes.Equal(data, px) || hex.EncodeToString(sum[:]) != rc["sha256"] {
		t.Fatal("the delivered bytes are not the render's, or not the receipt's hash")
	}
	noNativeFiles(t, f.frames, nonce)
}

func must(fd int, err error) int {
	if err != nil {
		panic(err)
	}
	return fd
}

// Freshness: an answer for any other nonce (an older request, or one a guest wrote) is never taken.
func TestNativeCaptureIgnoresAnotherNoncesAnswer(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	nh := startNativeHost(t, f.frames, func(n, s int) (map[string]any, []byte, int) {
		return map[string]any{"ok": true, "w": 402, "h": 874}, bytes.Repeat([]byte{9}, 402*874*4), n + 1
	})
	r, fd := captureCall(t, f, 2, nativeParams(t, f, 1, 300))
	if fd >= 0 {
		_ = syscall.Close(fd)
		t.Fatal("another request's render was delivered")
	}
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "timeout" {
		t.Fatal(r)
	}
	noNativeFiles(t, f.frames, <-nh.seen)
}

func TestNativeCaptureRefusesABadAnswer(t *testing.T) {
	cases := []struct {
		name, why string
		answer    func(n, s int) (map[string]any, []byte, int)
	}{
		{"not ok", "native-error", func(n, s int) (map[string]any, []byte, int) {
			return map[string]any{"ok": false, "error": "\x1b]0;pwned\x07"}, nil, n
		}},
		{"out of bounds", "native-size", func(n, s int) (map[string]any, []byte, int) {
			return map[string]any{"ok": true, "w": 5000, "h": 1}, bytes.Repeat([]byte{1}, 5000*4), n
		}},
		{"wrong size", "", func(n, s int) (map[string]any, []byte, int) {
			return map[string]any{"ok": true, "w": 402, "h": 874}, bytes.Repeat([]byte{1}, 402*874*4+4), n // a pixel long
		}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			nh := startNativeHost(t, f.frames, c.answer)
			r, fd := captureCall(t, f, 2, nativeParams(t, f, 1, answerMs))
			if fd >= 0 {
				_ = syscall.Close(fd)
				t.Fatal("a bad answer was delivered")
			}
			e, ok := r["error"].(map[string]any)
			if !ok || e["code"] != "device-failed" || (c.why != "" && e["data"].(map[string]any)["why"] != c.why) {
				t.Fatal(r)
			}
			if strings.Contains(fmt.Sprint(e), "pwned") {
				t.Fatal("the guest's error text was echoed")
			}
			noNativeFiles(t, f.frames, <-nh.seen)
		})
	}
}

func TestNativeParamsAreStrictAndFenced(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	p := capParams(t, f, 500)
	for _, bad := range []any{map[string]any{"scale": 4}, map[string]any{"scale": 1, "x": 1}, map[string]any{}, 2} {
		q := map[string]any{"epoch": p["epoch"], "generation": p["generation"], "timeout_ms": 500, "native": bad}
		b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "frame.capture", "params": q, "v": 2}, ctrlMaxRequest)
		if r := rawCall(t, f.dial(t), b); r != nil {
			t.Fatalf("answered native %v: %v", bad, r)
		}
	}
	q := map[string]any{"epoch": p["epoch"], "generation": p["generation"].(float64) + 1, "timeout_ms": 500,
		"native": map[string]any{"scale": 1}}
	r, fd := captureCall(t, f, 2, q)
	if fd >= 0 {
		t.Fatal("a fenced-off capture carried a descriptor")
	}
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "stale-session" {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-native-shot.req")); err == nil {
		t.Fatal("a fenced-off native capture wrote a request")
	}
}
