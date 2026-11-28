package observe

import (
	"strconv"
)

// A label in the accessibility tree is not proof the app drew it: a Flutter app without Metal lists its onboarding labels over a white
// screen. find --drawn asks for ink: pixels inside the node's frame that differ from the box's own dominant colour (text, an icon, a
// control's edge). Python's node_ink and node_drawn.
const (
	// inkDelta is how far a channel must be from the dominant colour for the pixel to be ink.
	inkDelta = 40
	// InkMinShare and InkMinPixels are how much ink a drawn node has.
	InkMinShare  = 0.004
	InkMinPixels = 6
	// inkTop is the first display row the ink looks at (below the status bar).
	inkTop = 54
)

// Ink is the share and the number of ink pixels in a frame's box.
type Ink struct {
	Share  float64
	Pixels int
}

// NodeInk is the ink inside frame (display points, which are pixels on the presented frame) of an RGBA image width by height, below the
// status bar. false: the box is off the screen or under two pixels across.
func NodeInk(rgba []byte, width, height int, frame []float64) (Ink, bool) {
	if len(rgba) == 0 || len(frame) < 4 || width <= 0 || height <= 0 {
		return Ink{}, false
	}
	x, y, w, h := frame[0], frame[1], frame[2], frame[3]
	x0, y0 := max(0, int(x)), max(inkTop, int(y))
	x1, y1 := min(width, int(x+w+0.999)), min(height, int(y+h+0.999))
	if x1-x0 < 2 || y1-y0 < 2 {
		return Ink{}, false
	}
	if len(rgba) < width*height*4 {
		return Ink{}, false
	}
	rowBytes := width * 4
	total := (x1 - x0) * (y1 - y0)
	// The dominant colour is the quantised one seen most; the first seen wins a tie, as a Python dict's max does.
	counts := map[uint16]int{}
	order := make([]uint16, 0, 64)
	for row := y0; row < y1; row++ {
		line := rgba[row*rowBytes+x0*4 : row*rowBytes+x1*4]
		for k := 0; k+2 < len(line); k += 4 {
			q := uint16(line[k]>>4)<<8 | uint16(line[k+1]>>4)<<4 | uint16(line[k+2]>>4)
			if _, seen := counts[q]; !seen {
				order = append(order, q)
			}
			counts[q]++
		}
	}
	dominant, best := order[0], 0
	for _, q := range order {
		if counts[q] > best {
			dominant, best = q, counts[q]
		}
	}
	d0, d1, d2 := int(dominant>>8)<<4+8, int(dominant>>4&0xf)<<4+8, int(dominant&0xf)<<4+8
	ink := 0
	for row := y0; row < y1; row++ {
		line := rgba[row*rowBytes+x0*4 : row*rowBytes+x1*4]
		for k := 0; k+2 < len(line); k += 4 {
			if max(abs(int(line[k])-d0), abs(int(line[k+1])-d1), abs(int(line[k+2])-d2)) > inkDelta {
				ink++
			}
		}
	}
	share, _ := strconv.ParseFloat(strconv.FormatFloat(float64(ink)/float64(total), 'f', 4, 64), 64)
	return Ink{Share: share, Pixels: ink}, true
}

// NodeDrawn says the frame holds enough ink to be drawn.
func NodeDrawn(rgba []byte, width, height int, frame []float64) bool {
	ink, ok := NodeInk(rgba, width, height, frame)
	return ok && ink.Share >= InkMinShare && ink.Pixels >= InkMinPixels
}
