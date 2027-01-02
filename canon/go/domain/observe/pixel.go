package observe

import (
	"fmt"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
)

// A pixel condition of expect: "X,Y=RRGGBB" (the point is that colour) or "X,Y,W,H=RRGGBB@P" (at least P % of the region is), in
// display points; "~T" is the per-channel tolerance (default 24) and "!=" is "is not that colour" / "fewer than P %".

const (
	pixelTolerance = 24
	pixelShare     = 50.0
)

var pixelCondition = lazyre.New(`^\s*(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?),(\d+(?:\.\d+)?))?\s*(!?=)\s*#?([0-9a-fA-F]{6})` +
	`(?:~(\d+))?(?:@(\d+(?:\.\d+)?)%?)?\s*$`)

// PixelSpec is one parsed pixel condition.
type PixelSpec struct {
	Text      string
	RGB       [3]int
	X, Y      int
	W, H      int
	Tolerance int
	Share     float64
	Region    bool
	Want      bool
}

// ParsePixel reads a pixel condition for a display of width by height points. The error is the usage message.
func ParsePixel(text string, width, height int) (PixelSpec, error) {
	m := pixelCondition.FindStringSubmatch(text)
	if m == nil {
		return PixelSpec{}, fmt.Errorf("a pixel condition is X,Y=RRGGBB or X,Y,W,H=RRGGBB@SHARE (points; ~T tolerance, != for \"not\"): got %s", PyRepr(text))
	}
	num := func(s string) float64 { v, _ := strconv.ParseFloat(s, 64); return v }
	x, y := num(m[1]), num(m[2])
	region := m[3] != ""
	w, h := num(m[3]), num(m[4])
	if x >= float64(width) || y >= float64(height) || region && (w < 1 || h < 1) {
		return PixelSpec{}, fmt.Errorf("pixel condition %s is off the %dx%d pt screen", PyRepr(text), width, height)
	}
	spec := PixelSpec{Text: strings.TrimSpace(text), X: int(x), Y: int(y), W: 1, H: 1, Region: region, Want: m[5] == "=", Tolerance: pixelTolerance,
		Share: 100.0}
	if region {
		spec.W, spec.H, spec.Share = int(min(w, float64(width-int(x)))), int(min(h, float64(height-int(y)))), pixelShare
	}
	for i := range 3 {
		v, _ := strconv.ParseInt(m[6][2*i:2*i+2], 16, 32)
		spec.RGB[i] = int(v)
	}
	if m[7] != "" {
		spec.Tolerance, _ = strconv.Atoi(m[7])
	}
	if m[8] != "" {
		spec.Share = num(m[8])
	}
	return spec, nil
}

// Look says whether the condition holds on a frame of RGBA pixels width points wide, and what was there.
func (s *PixelSpec) Look(raw []byte, width int) (holds bool, seen string) {
	if len(raw) == 0 {
		return false, "no frame"
	}
	stride := width * 4
	hit, total := 0, s.W*s.H
	for y := s.Y; y < s.Y+s.H; y++ {
		for x := s.X; x < s.X+s.W; x++ {
			o := y*stride + x*4
			if o+2 >= len(raw) {
				continue
			}
			if abs(int(raw[o])-s.RGB[0]) <= s.Tolerance && abs(int(raw[o+1])-s.RGB[1]) <= s.Tolerance && abs(int(raw[o+2])-s.RGB[2]) <= s.Tolerance {
				hit++
			}
		}
	}
	share := 100.0 * float64(hit) / float64(total)
	isColour := share >= s.Share && hit > 0
	if s.Region {
		seen = fmt.Sprintf("%.1f %% of the region is within %d of #%02x%02x%02x", share, s.Tolerance, s.RGB[0], s.RGB[1], s.RGB[2])
	} else {
		o := s.Y*stride + s.X*4
		seen = fmt.Sprintf("the pixel is #%02x%02x%02x", raw[o], raw[o+1], raw[o+2])
	}
	return isColour == s.Want, seen
}

func abs(v int) int {
	if v < 0 {
		return -v
	}
	return v
}
