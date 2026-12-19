package devicehub

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"time"

	"frostline/domain/motion"
)

// screenWords are what the panel shows, in place of the last frame, while live's screen record says no frame comes: the
// app is in the background (`device home`), the device is locked (`device lock`), or the display stopped drawing. A
// "shown" record has none: the next frame paints.
var screenWords = map[string]string{"home": "app in the background", "locked": "locked", "stalled": "screen not drawing"}

var (
	screenBack = color.RGBA{R: 0x1c, G: 0x1c, B: 0x1e, A: 0xff}
	screenText = color.RGBA{R: 0xd1, G: 0xd1, B: 0xd6, A: 0xff}
)

// stateFrame is a plain w x h JPEG with words in the middle, in the 5x7 glyphs: one glyph pixel per 100 pixels of width,
// smaller when the words would not fit.
func stateFrame(w, h int, words string) ([]byte, error) {
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	for i := 0; i < len(img.Pix); i += 4 {
		img.Pix[i], img.Pix[i+1], img.Pix[i+2], img.Pix[i+3] = screenBack.R, screenBack.G, screenBack.B, screenBack.A
	}
	n := len([]rune(words))
	scale := max(1, min(w/100, w/(6*n+2)))
	x0, y := (w-(6*n-1)*scale)/2, (h-7*scale)/2
	for i, ch := range []rune(words) {
		for r, bits := range motion.Glyph(ch) {
			for k := range 5 {
				if bits>>(4-k)&1 == 1 {
					fill(img, x0+(6*i+k)*scale, y+r*scale, scale)
				}
			}
		}
	}
	var out bytes.Buffer
	if err := jpeg.Encode(&out, img, &jpeg.Options{Quality: 85}); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

// fill paints one glyph pixel, a scale x scale square, clipped to img.
func fill(img *image.RGBA, x, y, scale int) {
	b := img.Bounds()
	for yy := max(y, b.Min.Y); yy < min(y+scale, b.Max.Y); yy++ {
		for xx := max(x, b.Min.X); xx < min(x+scale, b.Max.X); xx++ {
			img.SetRGBA(xx, yy, screenText)
		}
	}
}

// showScreen acts on one of live's screen records. For home, locked or stalled it replaces the newest frame with a plain
// frame of the same size that says so, so the panel never shows a frozen picture as if it were live, and a viewer who joins
// while the device is locked never gets the picture from before the lock. Without a frame size there is
// nothing to draw at: the held frame is dropped instead, so a late joiner gets no picture rather than the old one (SEC-3492
// F4).
func (s *session) showScreen(screen string, now time.Time) {
	words, ok := screenWords[screen]
	if !ok {
		return
	}
	s.mu.Lock()
	w, h := s.last.w, s.last.h
	s.mu.Unlock()
	if w <= 0 || h <= 0 {
		s.mu.Lock()
		s.last.jpeg = nil
		s.mu.Unlock()
		return
	}
	picture, err := stateFrame(w, h, words)
	if err != nil {
		s.trace("%s: %s, and its frame could not be drawn: %v", s.name, words, err)
		picture = nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.last = frame{jpeg: picture, seq: s.last.seq, gen: s.last.gen, w: w, h: h, presented: now}
	s.wake()
	s.trace("%s: %s", s.name, words)
}
