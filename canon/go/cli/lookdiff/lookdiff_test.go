package lookdiff

import (
	"bytes"
	"encoding/binary"
	"errors"
	"image"
	"image/color"
	"image/png"
	"slices"
	"testing"

	"frostline/schema"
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

// A phone that folds has no bar across the top: its clock stands in the corner, as a column or, in an app of an older SDK, as a row.
func TestTheClockInTheCornerIsTheStatusBar(t *testing.T) {
	for _, c := range []struct {
		want []Mask
		w, h int
	}{
		{[]Mask{{HomeIndicator, 0, 644, 466, 34}, {StatusBar, 382, 0, 84, 174}, {StatusBar, 266, 0, 200, 82}}, 466, 678}, // closed
		{[]Mask{{HomeIndicator, 0, 635, 951, 34}, {StatusBar, 867, 0, 84, 124}, {StatusBar, 807, 0, 144, 82}}, 951, 669}, // as it lies open
		{[]Mask{{HomeIndicator, 0, 432, 678, 34}}, 678, 466},                                                             // closed and turned: at either end
	} {
		if got := Bars(c.w, c.h); !slices.Equal(got, c.want) {
			t.Errorf("%dx%d: %+v, want %+v", c.w, c.h, got, c.want)
		}
	}
}

// The iPhone 17's masks are the ones it always had; another device's go by its own screen, and only an iPad shows a status bar on its side.
func TestBarsAreTheScreensOwn(t *testing.T) {
	if got, want := Bars(402, 874), []Mask{{HomeIndicator, 0, 840, 402, 34}, {StatusBar, 0, 0, 402, 59}}; !slices.Equal(got, want) {
		t.Errorf("iPhone 17: %+v, want %+v", got, want)
	}
	for _, s := range schema.Screens {
		if s.Clock[0][0] > 0 {
			continue // TestTheClockInTheCornerIsTheStatusBar
		}
		if got, want := Bars(s.Width, s.Height), []Mask{{HomeIndicator, 0, s.Height - s.HomeIndicator, s.Width, s.HomeIndicator},
			{StatusBar, 0, 0, s.Width, s.StatusBar + 5}}; !slices.Equal(got, want) {
			t.Errorf("%s: %+v, want %+v", s.ID, got, want)
		}
		want := []Mask{{HomeIndicator, 0, s.Width - s.HomeIndicatorSide, s.Height, s.HomeIndicatorSide}}
		if s.Pad {
			want = append(want, Mask{StatusBar, 0, 0, s.Height, s.StatusBar + 5})
		}
		if got := Bars(s.Height, s.Width); !slices.Equal(got, want) {
			t.Errorf("%s on its side: %+v, want %+v", s.ID, got, want)
		}
	}
}

func TestLabelDiffCountsMovesAndMasks(t *testing.T) {
	old := []Label{{"Feed", 40, 160}, {"Item", 10, 100}, {"Item", 10, 120}, {"Clock", 5, 5}}
	now := []Label{{"Feed", 40, 180}, {"Item", 10, 100}, {"Item", 10, 120}, {"Item", 1, 300}, {"New", 1, 300}, {"Clock", 12, 12}}
	diff := DiffLabels(old, now, Bars(402, 874))
	if len(diff.Added) != 2 || diff.Added[0] != "Item" || diff.Added[1] != "New" || len(diff.Moved) != 1 || diff.Moved[0].Label != "Feed" || len(diff.Removed) != 0 {
		t.Fatalf("diff = %+v", diff)
	}
	if got := DiffLabels(old, now, nil); len(got.Moved) != 2 {
		t.Fatalf("without the mask the clock moved too: %+v", got)
	}
}

// test_lookdiff.Labels: a repeated label is listed once with its count, duplicates count, a small nudge is not a move, and
// nothing against nothing is an empty diff.
func TestLabelDiffCountsRepeatsAndANudgeIsNotAMove(t *testing.T) {
	old := []Label{{"Item", 10, 200}, {"Item", 10, 300}}
	if d := DiffLabels(old, append(old, Label{"Item", 10, 400}), nil); !slices.Equal(d.Added, []string{"Item"}) || len(d.Removed) != 0 || len(d.Moved) != 0 {
		t.Errorf("a third Item: %+v", d)
	}
	var many []Label
	for i := range 13 {
		many = append(many, Label{"Forward", 10, float64(200 + i)})
	}
	if d := DiffLabels(nil, append(many, Label{"Back", 20, 150}), nil); !slices.Equal(d.Added, []string{"Back", "Forward x13"}) {
		t.Errorf("thirteen Forward: %+v", d)
	}
	if d := DiffLabels([]Label{{"A", 10, 200}}, []Label{{"A", 12, 203}}, nil); len(d.Moved) != 0 {
		t.Errorf("a nudge moved: %+v", d)
	}
	if d := DiffLabels(nil, nil, nil); d.Added == nil || d.Removed == nil || d.Moved == nil || len(d.Added)+len(d.Removed)+len(d.Moved) != 0 {
		t.Errorf("nothing against nothing: %+v", d)
	}
}

// phone is a 402 x 874 light RGBA frame with filled rectangles {x, y, w, h} in colour c.
func phone(c [3]byte, rects ...[4]int) []byte {
	const w, h = 402, 874
	pix := bytes.Repeat([]byte{250, 250, 250, 255}, w*h)
	for _, r := range rects {
		for y := r[1]; y < r[1]+r[3]; y++ {
			for x := r[0]; x < r[0]+r[2]; x++ {
				copy(pix[(y*w+x)*4:], []byte{c[0], c[1], c[2], 255})
			}
		}
	}
	return pix
}

// test_lookdiff.Regions on a phone frame: a changed band is one region with its share, two boxes apart are two, the top of the
// screen counts unless the status bar is masked, an equal frame is nothing, and many regions are cut to MaxRegions.
func TestRegionsOfAPhoneFrame(t *testing.T) {
	const w, h = 402, 874
	blank := phone([3]byte{})
	band := DiffRegions(blank, phone([3]byte{255, 0, 0}, [4]int{0, 400, 402, 100}), w, h, nil)
	if len(band.Regions) != 1 {
		t.Fatalf("band: %+v", band)
	}
	if g := band.Regions[0]; g.X != 0 || g.W != w || g.Y <= 400-Cell || g.Y > 400 || g.H < 100 || g.H > 100+2*Cell || g.Pct <= 80 ||
		abs64(band.ChangedPct-100.0*100/h) > 1 {
		t.Errorf("band: %+v, changed %v", g, band.ChangedPct)
	}
	two := phone([3]byte{}, [4]int{10, 200, 40, 40}, [4]int{300, 600, 40, 40})
	copy(two, phone([3]byte{1, 2, 3}, [4]int{0, 0, 402, 58})[:w*58*4])
	if got := DiffRegions(blank, two, w, h, nil); len(got.Regions) != 3 {
		t.Errorf("the top of the screen is part of the screen: %+v", got)
	}
	masked := DiffRegions(blank, two, w, h, Bars(w, h))
	if len(masked.Regions) != 2 {
		t.Fatalf("masked: %+v", masked)
	}
	for _, at := range [][2]int{{10, 200}, {300, 600}} {
		held := false
		for _, g := range masked.Regions {
			held = held || (g.X <= at[0] && at[0]+40 <= g.X+g.W && g.Y <= at[1] && at[1]+40 <= g.Y+g.H && g.W <= 40+2*Cell && g.H <= 40+2*Cell)
		}
		if !held {
			t.Errorf("no region holds the box at %v, with a cell or two of margin at most: %+v", at, masked.Regions)
		}
	}
	if same := DiffRegions(blank, blank, w, h, nil); len(same.Regions) != 0 || same.ChangedPct != 0 {
		t.Errorf("equal frames: %+v", same)
	}
	var dots [][4]int
	for x := 10; x < 380; x += 60 {
		for y := 150; y < 800; y += 80 {
			dots = append(dots, [4]int{x, y, 8, 8})
		}
	}
	if got := DiffRegions(blank, phone([3]byte{}, dots...), w, h, nil); len(got.Regions) != MaxRegions || len(dots) <= MaxRegions {
		t.Errorf("%d dots gave %d regions", len(dots), len(got.Regions))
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
