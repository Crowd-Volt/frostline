package inputverbs

import (
	"runtime"
	"testing"

	"frostline/domain/fls1"
)

// The largest raw image one frame carries (A8 4096x4095) makes its PNG within a bounded allocation (SEC-3247 probe:
// 65 MiB and 0.36 s): the host never decodes a PNG, it only encodes the guest's checked pixels.
func TestTheLargestImageEncodesWithinItsBound(t *testing.T) {
	w, h := uint64(4096), uint64(4095)
	px := make([]byte, w*h)
	for i := range px {
		px[i] = byte(i * 7919)
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	out, err := scenePNG(fls1.RawImage{Format: fls1.FormatA8, W: w, H: h, Pixels: px})
	runtime.ReadMemStats(&after)
	if err != nil || len(out) == 0 {
		t.Fatalf("encode: %d bytes, %v", len(out), err)
	}
	if got := after.TotalAlloc - before.TotalAlloc; got > 160<<20 {
		t.Fatalf("a %dx%d A8 image allocated %d MiB", w, h, got>>20)
	}
}
