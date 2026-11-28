package locator

// Element is a visible accessibility element that has a frame, as the question "what is under this point" needs it.
type Element struct {
	// Name is the element's label, text or class, already safe to print.
	Name string
	// Frame is x, y, width and height in points.
	Frame [4]float64
	// Target says the element is named or tappable; others are layout containers.
	Target bool
	// Covered says another view takes the touches at its centre.
	Covered bool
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
