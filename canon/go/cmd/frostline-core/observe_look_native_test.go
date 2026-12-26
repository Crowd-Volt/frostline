package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"image"
	"image/png"
	"testing"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
	observeverbs "frostline/service/verbs/observe"
)

type nativeLookFixture struct {
	zoomSessionFixture
	sample hostfacts.PNGSample
}

func (f *nativeLookFixture) CapturePNG(context.Context, ctrl.CaptureOptions, bool) (hostfacts.PNGSample, error) {
	return f.sample, nil
}

// nativeLookSample is a 3x iPhone frame of noise, the worst case for the encoder and for every byte cap on the way.
func nativeLookSample(t *testing.T) hostfacts.PNGSample {
	t.Helper()
	size := image.Pt(1206, 2622)
	raw := make([]byte, size.X*size.Y*4)
	state := uint32(1)
	for i := range raw {
		state ^= state << 13
		state ^= state >> 17
		state ^= state << 5
		raw[i] = byte(state)
		if i%4 == 3 {
			raw[i] = 255
		}
	}
	pixels, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), size, int64(len(raw)), guest.BGRA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := guest.EncodeUprightCapturePNG(t.Context(), &pixels, time.Unix(123, 0), false, model.Portrait)
	if err != nil {
		t.Fatal(err)
	}
	return hostfacts.PNGSample{Image: encoded, Receipt: ctrl.CaptureReceipt{Scale: 3}, Orientation: model.Portrait}
}

func TestLookScaleNativeAttachesTheAppsOwnFrame(t *testing.T) {
	t.Parallel()
	fixture := &nativeLookFixture{sample: nativeLookSample(t)}
	yes, native := true, "native"
	for name, tc := range map[string]struct {
		args   schema.LookArgs
		broker bool
	}{
		"execute":     {args: schema.LookArgs{Scale: &native, Image: &yes, BrokerFrame: &yes, InlinePng: &yes}, broker: true},
		"cli --image": {args: schema.LookArgs{Scale: &native, Image: &yes}},
	} {
		out := lookLabelReply{Width: 402, Height: 874}
		if err := addLookRender(t.Context(), fixture, &tc.args, model.Portrait, &out); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		picture, other := out.Image, out.InlinePNG
		if tc.broker {
			picture, other = out.InlinePNG, out.Image
		}
		if out.ImageScale != 3 || out.Width != 402 || out.Height != 874 || len(other) != 0 {
			t.Fatalf("%s: scale %d, %dx%d, other %d bytes", name, out.ImageScale, out.Width, out.Height, len(other))
		}
		config, err := png.DecodeConfig(bytes.NewReader(picture))
		if err != nil || config.Width != 1206 || config.Height != 2622 {
			t.Fatalf("%s: picture %dx%d: %v", name, config.Width, config.Height, err)
		}
	}
	args := schema.LookArgs{Scale: &native, Image: &yes}
	if err := addLookRender(t.Context(), fixture, &args, model.LandscapeLeft, &lookLabelReply{}); !errors.Is(err, ctrl.ErrStale) {
		t.Fatalf("a screen that turned: %v", err)
	}
}

// scale 1 is the presented frame; scale native leaves the presented encode out, as addLookRender attaches in its place.
func TestLookScaleOneKeepsThePresentedFrame(t *testing.T) {
	t.Parallel()
	raw := []byte{0, 2, 4, 255, 6, 8, 10, 255}
	pixels, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), image.Pt(2, 1), int64(len(raw)), guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	fixture := lookPixelFixture{frame: ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{CapturedAt: time.Unix(123, 0)}}, orientation: model.Portrait}
	yes, one, native := true, "1", "native"
	for _, tc := range []struct {
		scale    *string
		attached bool
	}{{nil, true}, {&one, true}, {&native, false}} {
		args := schema.LookArgs{Scale: tc.scale, Image: &yes, InlinePng: &yes, BrokerFrame: &yes}
		var out lookLabelReply
		if err := addLookPixels(t.Context(), &fixture, &args, model.Portrait, "", &out); err != nil {
			t.Fatal(err)
		}
		if observeverbs.AsksNative(&args) == tc.attached || (len(out.InlinePNG) > 0) != tc.attached || out.ImageScale != 0 {
			t.Fatalf("scale %v: presented picture attached = %v", tc.scale, len(out.InlinePNG) > 0)
		}
	}
}

func TestLookScaleNativeNeedsAPictureRequest(t *testing.T) {
	t.Parallel()
	for body, refused := range map[string]bool{
		`{"scale":"native"}`:                    true,
		`{"scale":"native","zoom":"Continue"}`:  true,
		`{"scale":"native","image":true}`:       false,
		`{"scale":"native","inline_png":true}`:  false,
		`{"scale":"native","out":"/tmp/a.png"}`: false,
		`{"scale":"1"}`:                         false,
		`{"scale":"native","diff":true}`:        true,
		`{"scale":"native","raw":true}`:         true,
	} {
		args, err := service.SchemaDecoder(catalog(), "look")(json.RawMessage(body))
		if err != nil {
			t.Fatal(err)
		}
		got := observeverbs.LookUsage(args)
		if (got != nil) != refused {
			t.Errorf("%s: refused = %v (%+v)", body, got != nil, got)
		}
	}
}
