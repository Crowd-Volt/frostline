package main

import (
	"context"
	"errors"
	"fmt"
	"image"
	"io"
	"math"
	"strconv"
	"strings"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
)

var errLookZoom = errors.New("zoom needs one visible label or a small x,y,w,h region")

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
	crop, err := lookZoomBox(ctx, session, target, int(out.Width), int(out.Height))
	if err != nil {
		return err
	}
	const scale = 3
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
	if !valid || w != out.Width*scale || h != out.Height*scale {
		return guest.ErrInvalidPixels
	}
	encoded, err := guest.EncodeCaptureCropPNG(ctx, &capture.Pixels, capture.Receipt.CapturedAt, orient,
		image.Rectangle{Min: crop.Min.Mul(scale), Max: crop.Max.Mul(scale)})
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

func lookZoomBox(ctx context.Context, session lookZoomSession, target string, w, h int) (image.Rectangle, error) {
	if target == "" || len(target) > 256 {
		return image.Rectangle{}, errLookZoom
	}
	if region, ok := parseZoom(target); ok {
		return boundedZoom(region, w, h)
	}
	hits, err := session.MatchLabels(ctx, target, false)
	if err != nil {
		return image.Rectangle{}, err
	}
	var box [4]float64
	found := false
	for i := range hits {
		if len(hits[i].Frame) != 4 || hits[i].Label == "<secure field>" {
			continue
		}
		region := [4]float64(hits[i].Frame)
		if found && region != box {
			return image.Rectangle{}, errLookZoom
		}
		box, found = region, true
	}
	if !found {
		return image.Rectangle{}, errLookZoom
	}
	return boundedZoom(box, w, h)
}

func parseZoom(target string) ([4]float64, bool) {
	var box [4]float64
	parts := strings.Split(target, ",")
	if len(parts) != len(box) {
		return box, false
	}
	for i, part := range parts {
		v, err := strconv.ParseFloat(strings.TrimSpace(part), 64)
		if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
			return box, false
		}
		box[i] = v
	}
	return box, true
}

func boundedZoom(box [4]float64, w, h int) (image.Rectangle, error) {
	x, y, width, height := box[0], box[1], box[2], box[3]
	if width <= 0 || height <= 0 || x >= float64(w) || y >= float64(h) || x+width <= 0 || y+height <= 0 {
		return image.Rectangle{}, errLookZoom
	}
	left, top := int(max(0, math.Floor(x-4))), int(max(0, math.Floor(y-4)))
	right := int(min(float64(w), math.Ceil(x+width+4)))
	bottom := int(min(float64(h), math.Ceil(y+height+4)))
	if (right-left)*(bottom-top)*9 > 150_000 {
		return image.Rectangle{}, errLookZoom
	}
	return image.Rect(left, top, right, bottom), nil
}
