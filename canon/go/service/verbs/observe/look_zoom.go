package observeverbs

import (
	"context"
	"image"

	"frostline/domain/observe"
)

// LabelMatcher finds the elements of the screen a label names.
type LabelMatcher interface {
	MatchLabels(context.Context, string, bool) ([]observe.LabelMatch, error)
}

// ZoomBox is the region and the scale of a zoom on a w by h screen: the region asked for, or the one element target names.
func ZoomBox(ctx context.Context, session LabelMatcher, target string, w, h int) (image.Rectangle, uint8, error) {
	if target == "" || len(target) > 256 {
		return image.Rectangle{}, 0, observe.ErrZoom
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
			return image.Rectangle{}, 0, observe.ErrZoom
		}
		box, found = region, true
	}
	if !found {
		return image.Rectangle{}, 0, observe.ErrZoom
	}
	return observe.BoundedZoom(box, w, h)
}
