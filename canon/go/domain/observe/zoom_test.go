package observe

import (
	"errors"
	"image"
	"strings"
	"testing"
)

func TestBoundedZoomPadsClipsAndPicksAScale(t *testing.T) {
	t.Parallel()
	box, ok := ParseZoom("0, 1, 20, 30")
	if !ok {
		t.Fatal("valid rectangle was rejected")
	}
	got, scale, err := BoundedZoom(box, 402, 874)
	if err != nil || got != image.Rect(0, 0, 24, 35) || scale != 3 {
		t.Fatalf("crop %v at %dx, error %v", got, scale, err)
	}
	// a region too big for 3x comes back at a smaller scale (the DJ team's 0,180,402,280 was refused), not as an error
	for _, test := range []struct {
		box   [4]float64
		scale uint8
	}{{[4]float64{0, 180, 402, 280}, 1}, {[4]float64{0, 180, 200, 140}, 2}, {[4]float64{10, 10, 100, 100}, 3}} {
		if _, got, scaleErr := BoundedZoom(test.box, 402, 874); scaleErr != nil || got != test.scale {
			t.Fatalf("%v: scale %d, error %v", test.box, got, scaleErr)
		}
	}
	_, _, err = BoundedZoom([4]float64{0, 0, 402, 874}, 402, 874)
	if !errors.Is(err, ErrZoom) || !strings.Contains(err.Error(), "402x874 points") || !strings.Contains(err.Error(), "at most 150000") {
		t.Fatalf("oversized crop accepted or unexplained: %v", err)
	}
}
