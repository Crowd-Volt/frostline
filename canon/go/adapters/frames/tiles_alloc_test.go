package frames_test

import (
	"bytes"
	"crypto/sha256"
	"image"
	"testing"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/domain/model"
)

func settleCapture(tb testing.TB) (validated.Validated[validated.RGBA], model.Geometry) {
	tb.Helper()
	const width, height = 402, 874
	raw := bytes.Repeat([]byte{128, 64, 32, 255}, width*height)
	checked, err := guest.ValidatePixels(tb.Context(), bytes.NewReader(raw), image.Pt(width, height), int64(len(raw)),
		guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		tb.Fatal(err)
	}
	return checked, model.Geometry{Width: width, Height: height, Orientation: model.Portrait}
}

// A tap reads the tiles of tens of frames: each read must leave behind its hashes, not another copy of the frame.
func TestReadingTilesLeavesNoFrameBehind(t *testing.T) {
	capture, geometry := settleCapture(t)
	result := testing.Benchmark(func(b *testing.B) {
		b.ReportAllocs()
		for b.Loop() {
			if _, err := frames.ReadStillTiles(&capture, geometry, false); err != nil {
				b.Fatal(err)
			}
		}
	})
	if perRead := result.AllocedBytesPerOp(); perRead > 402*874*4/4 {
		t.Fatalf("one read of the tiles allocates %d bytes, a frame is %d", perRead, 402*874*4)
	}
}

func BenchmarkReadStillTiles(b *testing.B) {
	capture, geometry := settleCapture(b)
	b.ReportAllocs()
	for b.Loop() {
		if _, err := frames.ReadStillTiles(&capture, geometry, false); err != nil {
			b.Fatal(err)
		}
	}
}
