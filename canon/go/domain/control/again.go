package control

import (
	"math"

	"frostline/domain/observe"
)

// Again is c in a later look at the same screen: the control of its kind that stands where it stood. Its label may be another one by then
// (a wheel is named by the row it shows). false: it is gone, or went somewhere else.
func Again(nodes []observe.Node, c *Control) (Control, bool) {
	const moved = 24 // points: a row above it may have grown by a line
	if len(nodes) > nodesMost {
		return Control{}, false
	}
	x, y := middle(c.Frame)
	best, near := -1, float64(moved)
	for i := range nodes {
		if kindOf(&nodes[i]) != c.Kind {
			continue
		}
		f, ok := frame(&nodes[i])
		if !ok {
			continue
		}
		u, v := middle(f)
		// of a toggle and the switch in it, or a picker and the view that holds it, the one that was read before
		if d := math.Hypot(u-x, v-y) + math.Abs(f[2]-c.Frame[2])/8; d < near {
			best, near = i, d
		}
	}
	if best < 0 {
		return Control{}, false
	}
	out, ok := read(nodes, best, components(nodes))
	out.In = c.In
	return out, ok && len(out.Wheels) == len(c.Wheels)
}

// Shown is the value that c shows, as a person reads it: of a picker its wheels, from the left.
func (c *Control) Shown() []string {
	switch c.Kind {
	case Switch:
		if c.Value == "1" {
			return []string{"on"}
		}
		return []string{"off"}
	case Wheels:
		out := make([]string, len(c.Wheels))
		for i := range c.Wheels {
			out[i] = c.Wheels[i].Value
		}
		return out
	case Slider, Stepper:
	}
	return []string{c.Value}
}
