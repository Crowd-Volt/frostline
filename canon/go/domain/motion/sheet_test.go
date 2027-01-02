package motion

import (
	"bytes"
	"image"
	"image/color"
	"image/png"
	"testing"
)

func picture(t *testing.T, w, h int, c color.RGBA) []byte {
	t.Helper()
	m := image.NewRGBA(image.Rect(0, 0, w, h))
	for y := range h {
		for x := range w {
			m.SetRGBA(x, y, c)
		}
	}
	var out bytes.Buffer
	if err := png.Encode(&out, m); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

// Eight frames of a phone make one picture that a model reads without shrinking it, in the order they came.
func TestASheetHoldsItsFramesInOrderWithinTheSize(t *testing.T) {
	var frames []SheetFrame
	for i := range 8 {
		frames = append(frames, SheetFrame{Label: "16 ms", PNG: picture(t, 402, 874, color.RGBA{R: uint8(20 * i), G: 90, B: 200, A: 255})}) //nolint:gosec // small
	}
	body, err := Sheet(frames)
	if err != nil {
		t.Fatal(err)
	}
	sheet, err := png.Decode(bytes.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	size := sheet.Bounds().Size()
	if size.X > sheetSide || size.Y > sheetSide {
		t.Fatalf("the sheet is %v", size)
	}
	columns, scale := sheetGrid(8, 402, 874)
	if columns != 4 {
		t.Fatalf("%d in a line", columns)
	}
	tw, th := int(402*scale), int(874*scale)
	for i := range 8 {
		x, y := sheetGap+i%columns*(tw+sheetGap)+tw/2, sheetGap+i/columns*(th+sheetBar+sheetGap)+sheetBar+th/2
		if got, want := color.RGBAModel.Convert(sheet.At(x, y)), (color.RGBA{R: uint8(20 * i), G: 90, B: 200, A: 255}); got != want { //nolint:gosec // small
			t.Errorf("frame %d shows %v, want %v", i, got, want)
		}
	}
}

func TestASheetDoesNotEnlargeAndRefusesWhatItCannotDraw(t *testing.T) {
	if _, scale := sheetGrid(2, 100, 200); scale != 1 {
		t.Errorf("scale %v", scale)
	}
	if _, err := Sheet(nil); err == nil {
		t.Error("a sheet of nothing")
	}
	if _, err := Sheet(make([]SheetFrame, SheetMost+1)); err == nil {
		t.Error("a sheet of too many")
	}
	if _, err := Sheet([]SheetFrame{{PNG: []byte("no picture")}}); err == nil {
		t.Error("a sheet of no picture")
	}
}
