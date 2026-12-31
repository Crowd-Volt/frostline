package main

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

// light is what DisplayHost does with the first picture of a phone's other screen: the file has that picture's length and the
// present record its size, inside one bracket.
func (d *displayHost) light(t *testing.T, w, h int) {
	t.Helper()
	d.mu.Lock()
	defer d.mu.Unlock()
	d.prSeq.Add(1)
	d.writePR()
	d.size.Store(int64(w * h * 4))
	if err := os.Truncate(filepath.Join(d.frames, "display.rgba"), int64(w*h*4)); err != nil {
		t.Fatal(err)
	}
	var b [8]byte
	binary.LittleEndian.PutUint32(b[0:], uint32(w))
	binary.LittleEndian.PutUint32(b[4:], uint32(h))
	d.pwritePresent(b[:], 48)
	d.prSeq.Add(1)
	d.writePR()
}

func startTwoScreens(t *testing.T, f *fixture) {
	t.Helper()
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": 466.0, "screen_h": 678.0, "app_scale": 3.0,
		"screens": []any{[]any{466.0, 678.0}, []any{669.0, 951.0}}})
	if err != nil {
		t.Fatal(err)
	}
	f.dev = dev
	t.Cleanup(dev.close)
	f.serve(t, dev.dispatch, dev.sample, dev.tickWatch)
}

// A phone that is folded while the server runs: the picture has the size of the screen that is lit, and a tap is judged by it.
func TestACaptureHasTheSizeOfTheScreenThatIsLit(t *testing.T) {
	f := newFixture(t)
	startTwoScreens(t, f)
	d := startDisplayHost(t, f.frames, 466*678*4)
	p := capParams(t, f, 2000)
	for i, lit := range []struct{ w, h int }{{466, 678}, {669, 951}, {466, 678}} {
		if i > 0 {
			d.light(t, lit.w, lit.h)
		}
		r, fd := captureCall(t, f, 2+i, p)
		res, ok := r["result"].(map[string]any)
		if !ok || fd < 0 {
			t.Fatalf("%v: %v", lit, r)
		}
		_ = syscall.Close(fd)
		if res["width"] != float64(lit.w) || res["height"] != float64(lit.h) || res["bytes"] != float64(lit.w*lit.h*4) {
			t.Fatalf("lit %v, captured %v x %v, %v bytes", lit, res["width"], res["height"], res["bytes"])
		}
		if w, h := f.dev.screen(f.frames); w != float64(lit.w) || h != float64(lit.h) {
			t.Fatalf("lit %v, a tap is judged by %v x %v", lit, w, h)
		}
	}
}

// The device writes the present record: a size that is neither screen's changes nothing, and a phone with one screen never asks.
func TestOnlyASizeTheHostKnowsIsTheLitScreens(t *testing.T) {
	f := newFixture(t)
	startTwoScreens(t, f)
	d := startDisplayHost(t, f.frames, 466*678*4)
	d.light(t, 9000, 10)
	if w, h := f.dev.screen(f.frames); w != 466 || h != 678 {
		t.Fatalf("a made-up size was taken: %v x %v", w, h)
	}
	d.light(t, 669, 951)
	f.dev.screens = nil
	if w, h := f.dev.screen(f.frames); w != 466 || h != 678 {
		t.Fatalf("a phone with one screen took a size from the device: %v x %v", w, h)
	}
	for _, rows := range []any{nil, "466", []any{[]any{466.0, 678.0}}, []any{[]any{466.0, 678.0}, []any{466.0, 678.0}},
		[]any{[]any{466.0}, []any{669.0, 951.0}}, []any{[]any{466.5, 678.0}, []any{669.0, 951.0}}} {
		if got := twoScreens(map[string]any{"screens": rows}); got != nil {
			t.Fatalf("%v read as two screens: %v", rows, got)
		}
	}
	f.dev.screens = [][2]float64{{466, 678}, {669, 951}}
	if !f.dev.fitsAScreen(2007, 2853, 3) || !f.dev.fitsAScreen(2853, 2007, 3) || !f.dev.fitsAScreen(1398, 2034, 3) || f.dev.fitsAScreen(2008, 2853, 3) {
		t.Fatal("a native picture of either screen fits, a larger one does not")
	}
}
