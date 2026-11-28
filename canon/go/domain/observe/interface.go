package observe

import (
	"slices"

	"frostline/domain/model"
)

// ToInterface returns the nodes with their frames and centres in interface points (the orientation the user holds the device in).
// A portrait screen is the display as it is.
func ToInterface(nodes []Node, geometry *model.Geometry, orientation model.Orientation) []Node {
	out := slices.Clone(nodes)
	for i := range out {
		n := &out[i]
		if len(n.Frame) == 4 {
			box := geometry.InterfaceBox(orientation, n.Frame[0], n.Frame[1], n.Frame[2], n.Frame[3])
			n.Frame = box[:]
		}
		if len(n.Center) == 2 {
			x, y := geometry.InterfacePoint(orientation, n.Center[0], n.Center[1])
			n.Center = []float64{x, y}
		}
	}
	return out
}
