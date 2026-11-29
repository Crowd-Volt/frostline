package main

import (
	"context"
	"fmt"
	"image"
	"io"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
)

var errLookZoom = observe.ErrZoom

type lookBounds struct {
	X int `json:"x"`
	Y int `json:"y"`
	W int `json:"w"`
	H int `json:"h"`
}

type lookZoomSession interface {
	Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error)
	Orientation(context.Context) (model.Orientation, error)
	MatchLabels(context.Context, string, bool) ([]observe.LabelMatch, error)
}

func addLookZoom(ctx context.Context, session lookZoomSession, target string, orient model.Orientation, out *lookLabelReply) error {
	crop, picked, err := lookZoomBox(ctx, session, target, int(out.Width), int(out.Height))
	if err != nil {
		return err
	}
	scale := picked
	capture, err := session.Capture(ctx, ctrl.CaptureOptions{Native: true, Scale: scale, TimeoutMS: 5000})
	if err != nil {
		return err
	}
	current, err := session.Orientation(ctx)
	if err != nil {
		return err
	}
	if current != orient {
		return ctrl.ErrStale
	}
	pixels, valid := capture.Pixels.Value()
	geometry := model.Geometry{Orientation: orient, Width: int64(pixels.Size().X), Height: int64(pixels.Size().Y)}
	w, h := geometry.Bounds(model.SpaceInterface)
	if !valid || w != out.Width*int64(scale) || h != out.Height*int64(scale) {
		return guest.ErrInvalidPixels
	}
	encoded, err := guest.EncodeCaptureCropPNG(ctx, &capture.Pixels, capture.Receipt.CapturedAt, orient,
		image.Rectangle{Min: crop.Min.Mul(int(scale)), Max: crop.Max.Mul(int(scale))})
	if err != nil {
		return err
	}
	png, valid := encoded.Value()
	if !valid {
		return guest.ErrInvalidPixels
	}
	data, err := io.ReadAll(png.Reader())
	if err != nil {
		return fmt.Errorf("read checked zoom PNG: %w", err)
	}
	out.InlinePNG = data
	out.ImageScale = scale
	out.ImageBounds = &lookBounds{X: crop.Min.X, Y: crop.Min.Y, W: crop.Dx(), H: crop.Dy()}
	return nil
}

func lookZoomBox(ctx context.Context, session lookZoomSession, target string, w, h int) (image.Rectangle, uint8, error) {
	if target == "" || len(target) > 256 {
		return image.Rectangle{}, 0, errLookZoom
	}
	if region, ok := observe.ParseZoom(target); ok {
		return observe.BoundedZoom(region, w, h)
	}
	hits, err := session.MatchLabels(ctx, target, false)
	if err != nil {
		return image.Rectangle{}, 0, err
	}
	var box [4]float64
	found := false
	for i := range hits {
		if len(hits[i].Frame) != 4 || hits[i].Label == "<secure field>" {
			continue
		}
		region := [4]float64(hits[i].Frame)
		if found && region != box {
			return image.Rectangle{}, 0, errLookZoom
		}
		box, found = region, true
	}
	if !found {
		return image.Rectangle{}, 0, errLookZoom
	}
	return observe.BoundedZoom(box, w, h)
}
