package motion

import (
	"bytes"
	"encoding/binary"
	"hash/crc32"
	"image"
	"image/color"
	"image/png"
	"runtime"
	"strings"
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
	body, err := Sheet(frames, image.Pt(402, 874))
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
	if _, err := Sheet(nil, image.Pt(402, 874)); err == nil {
		t.Error("a sheet of nothing")
	}
	if _, err := Sheet(make([]SheetFrame, SheetMost+1), image.Pt(402, 874)); err == nil {
		t.Error("a sheet of too many")
	}
	if _, err := Sheet([]SheetFrame{{PNG: []byte("no picture")}}, image.Pt(402, 874)); err == nil {
		t.Error("a sheet of no picture")
	}
}

// says is a picture whose header claims another size than it has.
func says(t *testing.T, w, h uint32) []byte {
	t.Helper()
	body := picture(t, 8, 8, color.RGBA{A: 255})
	binary.BigEndian.PutUint32(body[16:], w) // the signature, the chunk's length and name, then its width and height
	binary.BigEndian.PutUint32(body[20:], h)
	binary.BigEndian.PutUint32(body[29:], crc32.ChecksumIEEE(body[12:29]))
	return body
}

// The pictures come from the device: one that says it is huge is refused by its header, before any room is made for it.
func TestASheetRefusesAPictureLargerThanTheScreenBeforeItIsDecoded(t *testing.T) {
	good, screen := picture(t, 402, 874, color.RGBA{A: 255}), image.Pt(402, 874)
	for name, tc := range map[string]struct {
		want   string
		frames [][]byte
	}{
		"huge":             {"picture 0 says it is 60000 by 60000, and the screen is 402 by 874", [][]byte{says(t, 60000, 60000)}},
		"huge, the second": {"picture 1 says it is 60000 by 60000", [][]byte{good, says(t, 60000, 60000)}},
		"one point more":   {"picture 0 says it is 403 by 874", [][]byte{says(t, 403, 874)}},
		"another size":     {"picture 1 says it is 402 by 800, and the first one 402 by 874", [][]byte{good, says(t, 402, 800)}},
		"turned half way":  {"and the first one 402 by 874", [][]byte{good, says(t, 874, 402)}},
	} {
		t.Run(name, func(t *testing.T) {
			frames := make([]SheetFrame, 0, len(tc.frames))
			for _, body := range tc.frames {
				frames = append(frames, SheetFrame{PNG: body})
			}
			var before, after runtime.MemStats
			runtime.ReadMemStats(&before)
			_, err := Sheet(frames, screen)
			runtime.ReadMemStats(&after)
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Errorf("error %v, want %q", err, tc.want)
			}
			if took := after.TotalAlloc - before.TotalAlloc; took > 1<<20 {
				t.Errorf("%d bytes were taken for a picture that is refused", took)
			}
		})
	}
	if _, err := Sheet([]SheetFrame{{PNG: picture(t, 874, 402, color.RGBA{A: 255})}}, screen); err != nil {
		t.Errorf("a phone on its side: %v", err)
	}
}
