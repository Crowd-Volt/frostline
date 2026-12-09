package guest

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"hash/crc32"
	"image"
	"testing"
	"time"
)

// pngChunks lists a PNG's chunk types after checking every CRC.
func pngChunks(t *testing.T, data []byte) []string {
	t.Helper()
	if len(data) < 8 || !bytes.Equal(data[:8], []byte("\x89PNG\r\n\x1a\n")) {
		t.Fatal("not a PNG")
	}
	var kinds []string
	for i := 8; i < len(data); {
		if i+12 > len(data) {
			t.Fatalf("truncated chunk at %d", i)
		}
		n := int(binary.BigEndian.Uint32(data[i:]))
		if i+12+n > len(data) {
			t.Fatalf("chunk at %d runs past the end", i)
		}
		kind, body := data[i+4:i+8], data[i+8:i+8+n]
		crc := crc32.NewIEEE()
		_, _ = crc.Write(kind)
		_, _ = crc.Write(body)
		if binary.BigEndian.Uint32(data[i+8+n:]) != crc.Sum32() {
			t.Fatalf("chunk %s: bad CRC", kind)
		}
		if string(kind) == "sRGB" && !bytes.Equal(body, []byte{0}) {
			t.Fatalf("sRGB rendering intent %v, want 0 as the Mac simulator's screenshots", body)
		}
		kinds = append(kinds, string(kind))
		i += 12 + n
	}
	return kinds
}

func TestCapturePNGIsTaggedSRGBRightAfterIHDR(t *testing.T) {
	input := []byte{255, 0, 0, 255, 0, 200, 80, 255}
	pixels, err := ValidatePixels(t.Context(), bytes.NewReader(input), image.Pt(2, 1), 8, RGBA8, sha256.Sum256(input))
	if err != nil {
		t.Fatal(err)
	}
	artifact, err := EncodeCapturePNG(t.Context(), &pixels, time.Unix(1, 0), false)
	if err != nil {
		t.Fatal(err)
	}
	value, valid := artifact.Value()
	if !valid {
		t.Fatal("no PNG")
	}
	var data bytes.Buffer
	if _, err := data.ReadFrom(value.Reader()); err != nil {
		t.Fatal(err)
	}
	kinds := pngChunks(t, data.Bytes())
	if len(kinds) < 3 || kinds[0] != "IHDR" || kinds[1] != "sRGB" {
		t.Fatalf("chunks %v, want IHDR then sRGB", kinds)
	}
	if value.Source().Size != int64(data.Len()) {
		t.Fatalf("source size %d, PNG is %d bytes", value.Source().Size, data.Len())
	}
}

func TestWithSRGBRefusesWhatImagePNGDidNotWrite(t *testing.T) {
	if _, err := withSRGB([]byte("\x89PNG\r\n\x1a\n")); err == nil {
		t.Fatal("a PNG without IHDR was tagged")
	}
}
