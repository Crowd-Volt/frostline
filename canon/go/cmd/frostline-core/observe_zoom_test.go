package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"image"
	"testing"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
)

func TestBoundedLookZoomPadsAndClipsToDisplay(t *testing.T) {
	t.Parallel()
	box, ok := parseZoom("0, 1, 20, 30")
	if !ok {
		t.Fatal("valid rectangle was rejected")
	}
	got, err := boundedZoom(box, 402, 874)
	if err != nil || got != image.Rect(0, 0, 24, 35) {
		t.Fatalf("crop %v, error %v", got, err)
	}
	if _, err := boundedZoom([4]float64{0, 0, 402, 874}, 402, 874); !errors.Is(err, errLookZoom) {
		t.Fatalf("oversized crop accepted: %v", err)
	}
}

type zoomSessionFixture struct {
	lookPixelFixture
}

func (*zoomSessionFixture) MatchLabels(context.Context, string, bool) ([]observe.LabelMatch, error) {
	return nil, errLookZoom
}

func TestLookZoomRejectsDimensionAndOrientationChanges(t *testing.T) {
	t.Parallel()
	size := image.Pt(12, 12)
	raw := bytes.Repeat([]byte{25, 50, 75, 255}, size.X*size.Y)
	pixels, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), size, int64(len(raw)), guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	fixture := zoomSessionFixture{lookPixelFixture{
		frame:       ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{CapturedAt: time.Unix(123, 0)}},
		orientation: model.Portrait,
	}}
	out := lookLabelReply{Width: 4, Height: 4}
	if err := addLookZoom(t.Context(), &fixture, "0,0,1,1", model.Portrait, &out); err != nil {
		t.Fatalf("valid native capture: %v", err)
	}
	fixture.orientation = model.LandscapeLeft
	if err := addLookZoom(t.Context(), &fixture, "0,0,1,1", model.Portrait, &out); !errors.Is(err, ctrl.ErrStale) {
		t.Fatalf("orientation changed: got %v", err)
	}
	fixture.orientation = model.Portrait
	out = lookLabelReply{Width: 3, Height: 4}
	if err := addLookZoom(t.Context(), &fixture, "0,0,1,1", model.Portrait, &out); !errors.Is(err, guest.ErrInvalidPixels) {
		t.Fatalf("native dimensions mismatch: got %v", err)
	}
}
