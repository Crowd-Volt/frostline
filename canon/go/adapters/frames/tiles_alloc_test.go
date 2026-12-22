package frames_test

import (
	"bytes"
	"crypto/sha256"
	"image"
	"io"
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

// A capture whose bytes are not the size it says is refused, short or long, and a frame read before does not fill the gap.
func TestTilesRefuseACaptureOfAnotherSize(t *testing.T) {
	good, geometry := settleCapture(t)
	if _, err := frames.ReadTiles(&good, geometry); err != nil {
		t.Fatal(err)
	}
	size := image.Pt(402, 874)
	for _, length := range []int{0, 1, 402*874*4 - 1, 402*874*4 + 1} {
		bad := validated.MintRGBA(size, func() io.Reader { return bytes.NewReader(make([]byte, length)) })
		if _, err := frames.ReadTiles(&bad, geometry); err == nil {
			t.Errorf("tiles of %d bytes were read", length)
		}
		if _, err := frames.ReadContent(&bad, geometry); err == nil {
			t.Errorf("content of %d bytes was read", length)
		}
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
