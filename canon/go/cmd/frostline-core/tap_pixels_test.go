package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"image"
	"testing"
	"time"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/ports/fake"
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

// stripedTiles is a grey 402x874 capture with a white column at x, over the content rows.
func stripedTiles(t *testing.T, x int) *frames.Tiles {
	t.Helper()
	const width, height = 402, 874
	raw := bytes.Repeat([]byte{128}, width*height*4)
	for row := 200; row < 600; row++ {
		for i := (row*width + x) * 4; i < (row*width+x+1)*4; i++ {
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

// A scroll bar fades in the last 8 columns for about a second after a push: it is not a moving screen (#1677). A change one
// column further in is content.
func TestTheScrollBarEdgeIsNotContent(t *testing.T) {
	plain := stripedTiles(t, 401)
	if diff, err := stripedTiles(t, 393).Diff(plain); err != nil || diff.Changed == nil {
		t.Fatalf("a column inside the content was not seen: %+v, %v", diff, err)
	}
	if diff, err := stripedTiles(t, 400).Diff(plain); err != nil || diff.Changed != nil {
		t.Fatalf("a column in the scroll bar edge counted as content: %+v, %v", diff, err)
	}
}

// contentCapture is a 402x874 capture, grey everywhere, with the 2 by 24 point caret at (85, 497) and a 40 point square at
// (150, 400) when asked for.
func contentCapture(t *testing.T, caretOn bool, squareAt int) frames.Content {
	t.Helper()
	const width, height = 402, 874
	raw := bytes.Repeat([]byte{128}, width*height*4)
	fill := func(x, y, w, h int) {
		for row := y; row < y+h; row++ {
			for i := (row*width + x) * 4; i < (row*width+x+w)*4; i++ {
				raw[i] = 255
			}
		}
	}
	if caretOn {
		fill(85, 497, 2, 24)
	}
	if squareAt > 0 {
		fill(150, squareAt, 40, 40)
	}
	checked, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), image.Pt(width, height), int64(len(raw)),
		guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	content, err := frames.ReadContent(&checked, model.Geometry{Width: width, Height: height, Orientation: model.Portrait})
	if err != nil {
		t.Fatal(err)
	}
	return content
}

// A focused field's caret blinks forever: the pixel wait of the tap-ready rule lets it through (Python's thin box rule), as it
// does not let a moving block through. Ice Cubes' Add Account sheet measured 2.06 s of waiting here when the damage was a grid tile.
func TestThePixelWaitLetsACaretBlinkThroughAndHoldsForAMovingBlock(t *testing.T) {
	t.Parallel()
	const poll = 50 * time.Millisecond
	run := func(frame func(n int) frames.Content) (quietResult, time.Duration) {
		n := 0
		reader := contentReader(t.Context(), func(context.Context) (frames.Content, error) { n++; return frame(n), nil })
		clock := fake.NewClock(10_000 * ms)
		busy := &script{steps: []reading{look(9_950*ms, 5, content, false)}}
		started := clock.Now()
		result, err := quietWatch(t.Context(), clock, hostTimes, busy.read, reader)
		if err != nil {
			t.Fatal(err)
		}
		return result, time.Duration(clock.Now() - started)
	}
	blink, took := run(func(n int) frames.Content { return contentCapture(t, n/8%2 == 0, 0) }) // on for 8 captures, off for 8
	if !blink.Quiet || !blink.Pixels || took > 500*time.Millisecond {
		t.Fatalf("a blinking caret: %+v after %v", blink, took)
	}
	if poll*5 > took {
		t.Fatalf("the wait ended before the quiet time: %v", took)
	}
	moving, _ := run(func(n int) frames.Content { return contentCapture(t, false, 200+n*4) })
	if moving.Quiet {
		t.Fatalf("a block that moves every capture: %+v", moving)
	}
	// a blink that moves elsewhere is another change, not the caret: the first thin box is the mask
	elsewhere, _ := run(func(n int) frames.Content {
		if n%2 == 0 {
			return contentCapture(t, true, 0)
		}
		return contentCapture(t, false, 600) // a square far from the caret
	})
	if elsewhere.Quiet {
		t.Fatalf("a caret and a block that keeps changing: %+v", elsewhere)
	}
}
