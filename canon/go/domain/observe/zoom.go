package observe

import (
	"errors"
	"fmt"
	"image"
	"math"
	"strconv"
	"strings"
)

// ErrZoom is a zoom that names no region of the screen.
var ErrZoom = errors.New("zoom needs one visible label or a small x,y,w,h region")

// ParseZoom reads a zoom region "x,y,w,h" in points.
func ParseZoom(target string) ([4]float64, bool) {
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

// zoomPixels is the most pixels an inline zoom may hold (the image goes to the caller's context).
const zoomPixels = 150_000

// BoundedZoom is the padded crop of box inside a w x h screen and the scale it is taken at: 3, or 2 or 1 when the region is too big
// for that many pixels, so a whole list (0,180,402,280) comes back at 1x where a button comes back at 3x.
func BoundedZoom(box [4]float64, w, h int) (image.Rectangle, uint8, error) {
	x, y, width, height := box[0], box[1], box[2], box[3]
	if width <= 0 || height <= 0 || x >= float64(w) || y >= float64(h) || x+width <= 0 || y+height <= 0 {
		return image.Rectangle{}, 0, ErrZoom
	}
	left, top := int(max(0, math.Floor(x-4))), int(max(0, math.Floor(y-4)))
	right := int(min(float64(w), math.Ceil(x+width+4)))
	bottom := int(min(float64(h), math.Ceil(y+height+4)))
	area := (right - left) * (bottom - top)
	for scale := uint8(3); scale >= 1; scale-- {
		if area*int(scale)*int(scale) <= zoomPixels {
			return image.Rect(left, top, right, bottom), scale, nil
		}
	}
	return image.Rectangle{}, 0, fmt.Errorf("%w: %dx%d points is %d pixels even at 1x, and a zoom holds at most %d; ask for a smaller region (or use image)",
		ErrZoom, right-left, bottom-top, area, zoomPixels)
}
