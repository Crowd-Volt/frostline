package devicehub

import (
	"bytes"
	"image"
	"image/jpeg"
	"io"
	"testing"
	"time"
)

// nextSeed reads the stream's messages until a seed that is not skip, and returns it. The newest frame is written again
// every rest and idle time, so a stream that never changes fails here within 5 s instead of reading forever.
func nextSeed(t *testing.T, body io.Reader, skip string) []byte {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); ; {
		if time.Now().After(deadline) {
			t.Fatalf("no seed but %q in 5 s", skip)
		}
		kind, payload := readAvcc(t, body)
		if kind == kindEnd {
			t.Fatal("the stream ended")
		}
		if kind == kindSeed && string(payload) != skip {
			return payload
		}
	}
}

// decodeState decodes a state frame and says whether it is w x h with text-colored pixels in its middle band.
func decodeState(t *testing.T, picture []byte, w, h int) {
	t.Helper()
	img, err := jpeg.Decode(bytes.NewReader(picture))
	if err != nil {
		t.Fatalf("not a JPEG (%q...): %v", picture[:min(len(picture), 12)], err)
	}
	if b := img.Bounds(); b.Dx() != w || b.Dy() != h {
		t.Fatalf("state frame %dx%d, want %dx%d", b.Dx(), b.Dy(), w, h)
	}
	light := 0
	for y := h/2 - h/20; y < h/2+h/20; y++ {
		for x := range w {
			if r, _, _, _ := img.At(x, y).RGBA(); r > 0x9000 {
				light++
			}
		}
	}
	if light == 0 {
		t.Fatal("the state frame has no words in its middle")
	}
}

func TestAScreenRecordReplacesTheHeldFrameForEveryViewer(t *testing.T) {
	for word := range screenWords {
		t.Run(word, func(t *testing.T) {
			h := startHub(t, "")
			body := openStream(t, h, "alpha", "avcc")
			live := h.box.nextLive(t)
			live.frame(1, "JPEG-ONE", time.Now())
			if got := nextSeed(t, body, ""); string(got) != "JPEG-ONE" {
				t.Fatalf("first %q", got)
			}
			live.screen(word)
			decodeState(t, nextSeed(t, body, "JPEG-ONE"), 402, 874)
			// A viewer who joins now gets the state frame, never the picture from before.
			late := openStream(t, h, "alpha", "avcc")
			decodeState(t, nextSeed(t, late, ""), 402, 874)
			if !h.log.has("alpha: " + screenWords[word]) {
				t.Fatal("the trace does not say why no picture comes")
			}
			// "shown" paints nothing of its own; the next frame does, on the same stream and call.
			live.screen("shown")
			live.frame(2, "JPEG-TWO", time.Now())
			for deadline := time.Now().Add(5 * time.Second); string(nextSeed(t, body, "")) != "JPEG-TWO"; {
				if time.Now().After(deadline) {
					t.Fatal("JPEG-TWO never came")
				}
			}
			select {
			case again := <-h.box.lives:
				t.Fatalf("a second call on %s started", again.name)
			default:
			}
		})
	}
}

func TestShownAndUnknownScreenRecordsKeepTheFrame(t *testing.T) {
	s := &session{changed: make(chan struct{}), ended: make(chan struct{}), trace: t.Logf, name: "alpha"}
	s.last = frame{jpeg: []byte("JPEG"), w: 402, h: 874, gen: 3}
	for _, word := range []string{"shown", "dimmed", ""} {
		s.showScreen(word, time.Now())
		if string(s.last.jpeg) != "JPEG" || s.last.gen != 3 {
			t.Fatalf("%q changed the frame", word)
		}
	}
}

func TestAScreenRecordBeforeAnySizeShowsNothing(t *testing.T) {
	s := &session{changed: make(chan struct{}), ended: make(chan struct{}), trace: t.Logf, name: "alpha"}
	s.showScreen("locked", time.Now())
	if len(s.last.jpeg) != 0 || s.last.gen != 0 {
		t.Fatal("a state frame with no size")
	}
}

func TestStateFramesFitEverySize(t *testing.T) {
	for _, size := range []image.Point{{402, 874}, {1206, 2622}, {874, 402}, {40, 60}, {1, 1}} {
		for _, words := range screenWords {
			picture, err := stateFrame(size.X, size.Y, words)
			if err != nil {
				t.Fatalf("%v %q: %v", size, words, err)
			}
			img, err := jpeg.Decode(bytes.NewReader(picture))
			if err != nil || img.Bounds().Dx() != size.X || img.Bounds().Dy() != size.Y {
				t.Fatalf("%v %q: decoded %v, %v", size, words, img.Bounds(), err)
			}
		}
	}
	decodeState(t, mustState(t, 1206, 2622, "locked"), 1206, 2622)
}

func mustState(t *testing.T, w, h int, words string) []byte {
	t.Helper()
	picture, err := stateFrame(w, h, words)
	if err != nil {
		t.Fatal(err)
	}
	return picture
}
