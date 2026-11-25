package observe_test

import (
	"testing"

	"frostline/domain/observe"
)

func TestSummarizePixelsSkipsStatusRowsAndAlphaForColour(t *testing.T) {
	const width, height = 4, 2
	data := make([]byte, width*height*4)
	copy(data[16:], []byte{0x11, 0x22, 0x33, 0xff})
	copy(data[28:], []byte{0x11, 0x22, 0x33, 0x00})
	got, err := observe.SummarizePixels(data, width, height, 1)
	if err != nil || got.DominantColour != "#112233" || got.BlankPercent != 100 || got.SHA256 == got.ContentSHA256 {
		t.Fatalf("summarize: %+v, %v", got, err)
	}
	data[28] = 0x44
	tied, tieErr := observe.SummarizePixels(data, width, height, 1)
	if tieErr != nil || tied.DominantColour != "#112233" || tied.BlankPercent != 50 {
		t.Fatalf("first sampled colour on a tie: %+v, %v", tied, tieErr)
	}
}

func TestSummarizePixelsRejectsSizeMismatch(t *testing.T) {
	if _, err := observe.SummarizePixels(make([]byte, 15), 2, 2, 0); err == nil {
		t.Fatal("accepted short RGBA frame")
	}
}
