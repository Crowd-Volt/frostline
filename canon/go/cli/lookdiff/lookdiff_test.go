package lookdiff

import (
	"bytes"
	"encoding/binary"
	"errors"
	"image"
	"image/color"
	"image/png"
	"testing"
)

func TestDecodeReadsEveryFilterTheGoEncoderPicks(t *testing.T) {
	const w, h = 37, 29
	nrgba := image.NewNRGBA(image.Rect(0, 0, w, h))
	for y := range h {
		for x := range w {
			nrgba.SetNRGBA(x, y, color.NRGBA{R: byte(x * 7 % 256), G: byte(y * 9 % 256), B: byte((x*y + 3) % 256), A: 255})
		}
	}
	var buf bytes.Buffer
	if err := png.Encode(&buf, nrgba); err != nil {
		t.Fatal(err)
	}
	img, err := DecodePNG(buf.Bytes())
	if err != nil || img == nil || img.W != w || img.H != h || !bytes.Equal(img.Pix, nrgba.Pix) {
		t.Fatalf("RGBA picture did not round trip: %v", err)
	}
	rgb := image.NewRGBA(image.Rect(0, 0, w, h))
	copy(rgb.Pix, nrgba.Pix)
	opaque := image.NewRGBA(image.Rect(0, 0, w, h))
	copy(opaque.Pix, nrgba.Pix)
	buf.Reset()
	// An opaque image is written by Go as RGB (colour type 2): the alpha comes back as 255.
	if err := png.Encode(&buf, opaque); err != nil {
		t.Fatal(err)
	}
	if got, err := DecodePNG(buf.Bytes()); err != nil || !bytes.Equal(got.Pix, nrgba.Pix) {
		t.Fatal("RGB picture did not decode to opaque RGBA")
	}
}

func TestEncodeThenDecode(t *testing.T) {
	pix := bytes.Repeat([]byte{1, 2, 3, 255}, 5*4)
	got, err := DecodePNG(EncodePNG(5, 4, pix))
	if err != nil || !bytes.Equal(got.Pix, pix) {
		t.Fatal("round trip failed")
	}
}

func TestDecodeRefusesWhatItCannotTrust(t *testing.T) {
	good := EncodePNG(4, 4, make([]byte, 64))
	if img, err := DecodePNG(good[:len(good)-30]); img != nil || !errors.Is(err, ErrUnreadable) {
		t.Error("a truncated picture decoded")
	}
	if img, err := DecodePNG(append([]byte("junk"), good...)); img != nil || !errors.Is(err, ErrUnreadable) {
		t.Error("a picture with a bad signature decoded")
	}
	big := bytes.Clone(good)
	binary.BigEndian.PutUint32(big[16:], 3000)
	binary.BigEndian.PutUint32(big[20:], 3000)
	if img, err := DecodePNG(big); img != nil || err == nil {
		t.Errorf("a picture above the pixel limit was not refused with an error: %v", err)
	}
	wide := bytes.Clone(good)
	binary.BigEndian.PutUint32(wide[16:], 5000)
	if img, err := DecodePNG(wide); img != nil || !errors.Is(err, ErrUnreadable) {
		t.Errorf("an impossible width gave %v, %v", img, err)
	}
	interlaced := bytes.Clone(good)
	interlaced[28] = 1
	if img, err := DecodePNG(interlaced); img != nil || !errors.Is(err, ErrUnreadable) {
		t.Error("an interlaced picture decoded")
	}
}

func TestRegionsAreGridBlocksLargestFirstAndMasksAreLeftOut(t *testing.T) {
	const w, h = 96, 160
	oldPix := bytes.Repeat([]byte{200, 200, 200, 255}, w*h)
	newPix := bytes.Clone(oldPix)
	paint := func(x0, y0, size int) {
		for y := y0; y < y0+size; y++ {
			for x := x0; x < x0+size; x++ {
				copy(newPix[(y*w+x)*4:], []byte{10, 10, 10, 255})
			}
		}
	}
	paint(10, 50, 8)
	paint(60, 120, 16)
	diff := DiffRegions(oldPix, newPix, w, h, nil)
	if len(diff.Regions) != 2 || diff.Regions[0].X != 48 || diff.ChangedPct <= 0 {
		t.Fatalf("regions = %+v", diff)
	}
	masked := DiffRegions(oldPix, newPix, w, h, []Mask{{Name: "all", X: 0, Y: 0, W: w, H: h}})
	if len(masked.Regions) != 0 || masked.ChangedPct != 0 {
		t.Fatalf("a mask over everything left %+v", masked)
	}
}

func TestLabelDiffCountsMovesAndMasks(t *testing.T) {
	old := []Label{{"Feed", 40, 160}, {"Item", 10, 100}, {"Item", 10, 120}, {"Clock", 5, 5}}
	now := []Label{{"Feed", 40, 180}, {"Item", 10, 100}, {"Item", 10, 120}, {"Item", 1, 300}, {"New", 1, 300}, {"Clock", 12, 12}}
	diff := DiffLabels(old, now, []Mask{StatusBar})
	if len(diff.Added) != 2 || diff.Added[0] != "Item" || diff.Added[1] != "New" || len(diff.Moved) != 1 || diff.Moved[0].Label != "Feed" || len(diff.Removed) != 0 {
		t.Fatalf("diff = %+v", diff)
	}
	if got := DiffLabels(old, now, nil); len(got.Moved) != 2 {
		t.Fatalf("without the mask the clock moved too: %+v", got)
	}
}

func TestRoundIsHalfToEven(t *testing.T) {
	for in, want := range map[float64]float64{0.125: 0.12, 0.375: 0.38, 2.675: 2.67, 0.5: 0.5} {
		if got := Round(in, 2); got != want {
			t.Errorf("Round(%v) = %v, want %v", in, got, want)
		}
	}
}

func TestContactSheetNeedsTiles(t *testing.T) {
	if ContactSheet(nil) != nil {
		t.Error("an empty sheet is not a picture")
	}
	tile := Tile{W: 2, H: 2, Pix: make([]byte, 16)}
	img, err := DecodePNG(ContactSheet([]Tile{tile, tile, tile, tile, tile, tile}))
	if err != nil || img.W != 5*2+6*gap || img.H != 2*2+3*gap {
		t.Fatalf("sheet = %+v", img)
	}
}

func TestEncodePNGIsTaggedSRGB(t *testing.T) {
	data := EncodePNG(1, 1, []byte{255, 0, 0, 255})
	want := []byte("\x00\x00\x00\x01sRGB\x00\xae\xce\x1c\xe9")
	if len(data) < 33+len(want) || !bytes.Equal(data[33:33+len(want)], want) {
		t.Fatalf("no sRGB chunk right after IHDR: % x", data[:min(len(data), 48)])
	}
	if _, err := DecodePNG(data); err != nil {
		t.Fatal(err)
	}
}
