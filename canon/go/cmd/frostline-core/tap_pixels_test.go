package main

import (
	"bytes"
	"crypto/sha256"
	"image"
	"testing"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/domain/model"
)

// screenPixels is a 402x874 capture, grey everywhere except a white tile-sized box with its top left corner at (x, y).
func screenPixels(t *testing.T, x, y int) *frames.Tiles {
	t.Helper()
	const width, height = 402, 874
	raw := bytes.Repeat([]byte{128}, width*height*4)
	for row := y; row < y+40; row++ {
		for i := (row*width + x) * 4; i < (row*width+x+40)*4; i++ {
			raw[i] = 255
		}
	}
	checked, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), image.Pt(width, height), int64(len(raw)),
		guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	tiles, err := frames.ReadTiles(&checked, model.Geometry{Width: width, Height: height, Orientation: model.Portrait})
	if err != nil {
		t.Fatal(err)
	}
	return &tiles
}

// The effect compares the last capture with the one taken before the input, not with the one before it.
func TestThePixelsBeforeTheInputAreKept(t *testing.T) {
	e := &tapEvidence{}
	if _, known := e.pixelsChanged(nil); known {
		t.Fatal("compared before any capture")
	}
	keep := func(tiles *frames.Tiles, after model.MonotonicNS) {
		t.Helper()
		if _, err := e.keepCapture(tiles, after); err != nil {
			t.Fatal(err)
		}
	}
	keep(screenPixels(t, 10, 200), 0)
	keep(screenPixels(t, 150, 370), 100)
	keep(screenPixels(t, 150, 370), 100)
	if changed, known := e.pixelsChanged(nil); !known || !changed {
		t.Fatalf("a screen unlike the one before the input: changed %v, known %v", changed, known)
	}
	keep(screenPixels(t, 10, 200), 100)
	if changed, _ := e.pixelsChanged(nil); changed {
		t.Fatal("the screen is back as it was before the input")
	}
	// The box is back and only a looping tile differs.
	keep(screenPixels(t, 140, 360), 100)
	loop := &model.Rect{X: 0, Y: 356, Width: 402, Height: 64, Space: model.SpaceDisplay}
	everywhere, _ := e.pixelsChanged(nil)
	outside, _ := e.pixelsChanged(loop)
	if !everywhere || !outside {
		t.Fatalf("the box left its place before the input: everywhere %v, outside the loop %v", everywhere, outside)
	}
}
