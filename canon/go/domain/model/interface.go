package model

// A landscape or upside-down scene is rotated onto the portrait display, so what the guest reports in display points is
// turned into interface points, the coordinates a caller sees and sends (Python's to_interface and rect_to_interface).

// InterfacePoint turns a display point of a width by height display into the interface point of the given orientation.
func (g Geometry) InterfacePoint(o Orientation, x, y float64) (ix, iy float64) {
	width, height := float64(g.Width), float64(g.Height)
	switch o {
	case LandscapeRight:
		return y, width - x
	case LandscapeLeft:
		return height - y, x
	case UpsideDown:
		return width - x, height - y
	case Portrait:
	}
	return x, y
}

// DisplayPoint turns an interface point of the given orientation into the point of the width by height display (Python's
// to_display): InterfacePoint's inverse.
func (g Geometry) DisplayPoint(o Orientation, x, y float64) (dx, dy float64) {
	width, height := float64(g.Width), float64(g.Height)
	switch o {
	case LandscapeRight:
		return width - y, x
	case LandscapeLeft:
		return y, height - x
	case UpsideDown:
		return width - x, height - y
	case Portrait:
	}
	return x, y
}

// InterfaceBox turns a display rectangle, as x, y, width and height, into interface points.
func (g Geometry) InterfaceBox(o Orientation, x, y, w, h float64) (box [4]float64) {
	width, height := float64(g.Width), float64(g.Height)
	switch o {
	case LandscapeRight:
		return [4]float64{y, width - x - w, h, w}
	case LandscapeLeft:
		return [4]float64{height - y - h, x, h, w}
	case UpsideDown:
		return [4]float64{width - x - w, height - y - h, w, h}
	case Portrait:
	}
	return [4]float64{x, y, w, h}
}

// InterfaceRect turns a display evidence rectangle into an interface one.
func (g Geometry) InterfaceRect(o Orientation, r Rect) Rect {
	box := g.InterfaceBox(o, float64(r.X), float64(r.Y), float64(r.Width), float64(r.Height))
	return Rect{X: int64(box[0]), Y: int64(box[1]), Width: int64(box[2]), Height: int64(box[3]), Space: SpaceInterface}
}
