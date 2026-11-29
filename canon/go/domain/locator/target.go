package locator

// Element is a visible accessibility element that has a frame, as the question "what is under this point" needs it.
type Element struct {
	// CoveredAt is the frame of the node that takes the touches, when the observer names one. The test is made at the node's centre, so
	// a touch elsewhere in the node reaches it unless that frame holds the point too.
	CoveredAt *[4]float64
	// Name is the element's label, text or class, already safe to print.
	Name string
	// CoveredBy names what takes the touches at its centre: the label of the node that receives the touch, else the class of the
	// view that does.
	CoveredBy string
	// Frame is x, y, width and height in points.
	Frame [4]float64
	// Target says the element is named or tappable; others are layout containers.
	Target bool
	// Covered says another view takes the touches at its centre.
	Covered bool
}

// CoveredAtPoint is whether the touches at x, y are taken by what covers the element: false for an element that is not covered,
// and for a point outside the frame of what covers it.
func (e *Element) CoveredAtPoint(x, y float64) bool {
	if !e.Covered {
		return false
	}
	f := e.CoveredAt
	return f == nil || x >= f[0] && x < f[0]+f[2] && y >= f[1] && y < f[1]+f[3]
}

// At is Python's _point_target: the smallest named or tappable element whose frame holds the point, the later one of equals.
// found is false when there is none.
func At(elements []Element, x, y float64) (best Element, found bool) {
	for i := range elements {
		e := &elements[i]
		f := e.Frame
		if !e.Target || x < f[0] || x >= f[0]+f[2] || y < f[1] || y >= f[1]+f[3] {
			continue
		}
		if !found || f[2]*f[3] <= best.Frame[2]*best.Frame[3] {
			best, found = *e, true
		}
	}
	return best, found
}
