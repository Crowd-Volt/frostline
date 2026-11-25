package guest

import (
	"bytes"
	"crypto/sha256"
	"image"
	"image/color"
	"image/png"
	"testing"
	"time"

	"frostline/domain/model"
)

func TestEncodeCapturePNGHonorsAlphaAndHostTime(t *testing.T) {
	input := []byte{42, 85, 127, 64}
	pixels, err := ValidatePixels(t.Context(), bytes.NewReader(input), image.Pt(1, 1), 4, RGBA8, sha256.Sum256(input))
	if err != nil {
		t.Fatal(err)
	}
	capturedAt := time.Unix(123, 456)
	for _, alpha := range []bool{false, true} {
		artifact, encodeErr := EncodeCapturePNG(t.Context(), &pixels, capturedAt, alpha)
		if encodeErr != nil {
			t.Fatal(encodeErr)
		}
		value, valid := artifact.Value()
		if !valid || !value.Source().Captured.Equal(capturedAt) {
			t.Fatalf("capture PNG provenance missing, alpha=%v", alpha)
		}
		got, decodeErr := png.Decode(value.Reader())
		if decodeErr != nil {
			t.Fatal(decodeErr)
		}
		want := color.NRGBA{R: 42, G: 85, B: 127, A: 255}
		if alpha {
			want.A = 64
		}
		if color.NRGBAModel.Convert(got.At(0, 0)) != want {
			t.Fatalf("capture PNG pixel mismatch, alpha=%v", alpha)
		}
	}
}

func TestUprightPixelsRotatesDisplayToInterface(t *testing.T) {
	src := image.NewNRGBA(image.Rect(0, 0, 2, 3))
	red := uint8(1)
	for y := range 3 {
		for x := range 2 {
			src.SetNRGBA(x, y, color.NRGBA{R: red, A: 255})
			red++
		}
	}
	for _, tc := range []struct {
		first       []byte
		size        image.Point
		orientation model.Orientation
	}{
		{first: []byte{1, 2}, size: image.Pt(2, 3), orientation: model.Portrait},
		{first: []byte{6, 5}, size: image.Pt(2, 3), orientation: model.UpsideDown},
		{first: []byte{2, 4, 6}, size: image.Pt(3, 2), orientation: model.LandscapeRight},
		{first: []byte{5, 3, 1}, size: image.Pt(3, 2), orientation: model.LandscapeLeft},
	} {
		got := uprightPixels(src, tc.orientation)
		if got.Bounds().Size() != tc.size {
			t.Fatalf("%s: got dimensions %v, want %v", tc.orientation, got.Bounds().Size(), tc.size)
		}
		for x, want := range tc.first {
			if got.NRGBAAt(x, 0).R != want {
				t.Fatalf("%s: pixel %d got %d, want %d", tc.orientation, x, got.NRGBAAt(x, 0).R, want)
			}
		}
	}
}
