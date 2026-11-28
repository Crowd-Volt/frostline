package observe

import (
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strconv"

	"frostline/domain/model"
)

// find --scroll looks for a label further down a long list by scrolling to it: up to N pages, the visible tree read after each, until
// a node matches. Which way and when to stop come from the scroll view itself (the observer's `scrollers`: its content offset, its
// range and the direction the offset grows along), not from the labels. Python's scroll_find and its helpers.
const (
	// ScrollPage is a page: this share of the scroll view's visible extent.
	ScrollPage = 0.6
	// ScrollMinMove is the points of content offset that count as progress.
	ScrollMinMove = 1.0
	// ScrollMaxPages is the most pages a search may scroll (defaults.SCROLL_MAX_PAGES).
	ScrollMaxPages = 12
	// ScrollSwipeMS is how long a page's swipe takes: it ends at rest, no fling.
	ScrollSwipeMS = 700
)

// Axis is one direction a scroll view scrolls in.
type Axis struct {
	Name string      `json:"a"`
	Pos  json.Number `json:"pos"`
	Min  json.Number `json:"min"`
	Max  json.Number `json:"max"`
	D    [2]float64  `json:"d"`
}

// NumberFloat is a JSON number as a float.
func NumberFloat(n json.Number) float64 { return number(n) }

func number(n json.Number) float64 {
	v, _ := n.Float64()
	return v
}

// Scroller is a scroll view of the observer's read.
type Scroller struct {
	Class string          `json:"cls"`
	ID    json.RawMessage `json:"id"`
	Axes  []Axis          `json:"axes"`
	Frame [4]float64      `json:"f"`
}

// ToInterface is the scroll view in interface points: its frame, and the direction its offset grows along (the difference of two points,
// so the display's size cancels).
func (sc *Scroller) ToInterface(display *model.Geometry, o model.Orientation) Scroller {
	out := *sc
	if o == model.Portrait {
		return out
	}
	out.Frame = display.InterfaceBox(o, sc.Frame[0], sc.Frame[1], sc.Frame[2], sc.Frame[3])
	var origin model.Geometry
	ox, oy := origin.InterfacePoint(o, 0, 0)
	axes := slices.Clone(sc.Axes)
	for i := range axes {
		dx, dy := origin.InterfacePoint(o, axes[i].D[0], axes[i].D[1])
		axes[i].D = [2]float64{Round(dx-ox, 3), Round(dy-oy, 3)}
	}
	out.Axes = axes
	return out
}

// ScrollRef names a scroll view and axis to find again in a later read.
type ScrollRef struct {
	Class string
	ID    string
	Axis  string
	Frame [4]float64
}

// IDText is how a scroll view's id is compared between reads: its JSON, or empty for none.
func IDText(raw json.RawMessage) string { return idText(raw) }

func idText(raw json.RawMessage) string {
	if len(raw) == 0 || string(raw) == "null" {
		return ""
	}
	return string(raw)
}

// Room is how far the content can still go the way a page goes.
func (ax *Axis) Room(later bool) float64 {
	if later {
		return number(ax.Max) - number(ax.Pos)
	}
	return number(ax.Pos) - number(ax.Min)
}

// PickScroller is the scroll view a page moves: of the visible scroll views that can still go that way, the one with the most screen
// area (the page's main list, not a carousel inside a row), its vertical axis before its horizontal one.
func PickScroller(scrollers []Scroller, later bool) (*Scroller, *Axis) {
	var best *Scroller
	var bestAxis *Axis
	bestArea := -1.0
	for i := range scrollers {
		sc := &scrollers[i]
		area := sc.Frame[2] * sc.Frame[3]
		axes := slices.Clone(sc.Axes)
		slices.SortStableFunc(axes, func(a, b Axis) int {
			switch {
			case a.Name != "y" && b.Name == "y":
				return 1
			case a.Name == "y" && b.Name != "y":
				return -1
			}
			return 0
		})
		for k := range axes {
			if axes[k].Room(later) > ScrollMinMove && area > bestArea {
				ax := sc.Axes[slices.IndexFunc(sc.Axes, func(a Axis) bool { return a.Name == axes[k].Name })]
				best, bestAxis, bestArea = sc, &ax, area
				break
			}
		}
	}
	return best, bestAxis
}

// ScrollState is the scroll view and axis of ref in a later read: the nearest in frame to where it was.
func ScrollState(scrollers []Scroller, ref *ScrollRef) (*Scroller, *Axis) {
	if ref == nil {
		return nil, nil
	}
	var found *Scroller
	var foundAxis *Axis
	best := math.Inf(1)
	for i := range scrollers {
		sc := &scrollers[i]
		if sc.Class != ref.Class || idText(sc.ID) != ref.ID {
			continue
		}
		for k := range sc.Axes {
			if sc.Axes[k].Name != ref.Axis {
				continue
			}
			distance := 0.0
			for j := range 4 {
				distance += math.Abs(sc.Frame[j] - ref.Frame[j])
			}
			if distance < best {
				best, found, foundAxis = distance, sc, &sc.Axes[k]
			}
		}
	}
	return found, foundAxis
}

// ScrollPlan is a page: a drag along the axis's direction (the way the offset grows, so the viewport moves over the content), the
// opposite way for later content, through the middle of the visible part, 60% of its extent, clamped to the display.
func ScrollPlan(sc *Scroller, ax *Axis, later bool, width, height float64) (x0, y0, x1, y1 float64) {
	x, y, w, h := sc.Frame[0], sc.Frame[1], sc.Frame[2], sc.Frame[3]
	dx, dy := ax.D[0], ax.D[1]
	extent := math.Abs(dx)*w + math.Abs(dy)*h
	half := ScrollPage * extent / 2.0
	sign := 1.0
	if later {
		sign = -1.0
	}
	cx, cy := x+w/2.0, y+h/2.0
	clamp := func(v, hi float64) float64 { return math.Min(math.Max(v, 1.0), hi-1.0) }
	return clamp(cx-sign*dx*half, width), clamp(cy-sign*dy*half, height), clamp(cx+sign*dx*half, width), clamp(cy+sign*dy*half, height)
}

// ScrollReport is where a search stopped; its keys are written in the order Python's report grows them.
type ScrollReport struct {
	Offset json.Number
	Min    json.Number
	Max    json.Number
	// Stopped is found, limit (N pages), end (no room left that way), stuck (a page did not move it) or no-scroller; "none" before a page.
	Stopped   string
	Container string
	Axis      string
	ID        json.RawMessage
	Pages     int
	Requested int64
	// HasAxis says a scroll view was named: container, axis, offset and range are set.
	HasAxis bool
}

// Name sets the scroll view and axis the report speaks of.
func (r *ScrollReport) Name(sc *Scroller, ax *Axis) {
	r.HasAxis, r.Container, r.Axis = true, sc.Class, ax.Name
	r.Offset, r.Min, r.Max = ax.Pos, ax.Min, ax.Max
	r.ID = nil
	if truthyID(sc.ID) {
		r.ID = sc.ID
	}
}

// Moved records where the offset and range are after a page.
func (r *ScrollReport) Moved(ax *Axis) { r.Offset, r.Min, r.Max = ax.Pos, ax.Min, ax.Max }

func truthyID(raw json.RawMessage) bool {
	switch string(raw) {
	case "", "null", `""`, "0", "false", "[]", "{}":
		return false
	}
	return true
}

// MarshalJSON writes pages, stopped, requested, then the scroll view the search named.
func (r *ScrollReport) MarshalJSON() ([]byte, error) {
	out := fmt.Sprintf(`{"pages": %d, "stopped": %q, "requested": %d`, r.Pages, r.Stopped, r.Requested)
	if r.HasAxis {
		container, _ := json.Marshal(r.Container)
		axis, _ := json.Marshal(r.Axis)
		out += fmt.Sprintf(`, "container": %s, "axis": %s, "offset": %s, "range": [%s, %s]`, container, axis, r.Offset, r.Min, r.Max)
		if len(r.ID) != 0 {
			out += `, "id": ` + string(r.ID)
		}
	}
	return []byte(out + "}"), nil
}

// Note is the words for where a --scroll search stopped, appended to the not-found message.
func (r *ScrollReport) Note() string {
	if r == nil || r.Pages == 0 && (r.Stopped == "" || r.Stopped == "none") {
		return ""
	}
	why := map[string]string{"limit": "the page limit", "end": "the end of the content", "stuck": "a page that did not move the content",
		"no-scroller": "no scrollable view on screen", "found": "the match"}[r.Stopped]
	if why == "" {
		why = r.Stopped
	}
	where := ""
	if r.HasAxis {
		where = fmt.Sprintf(" at offset %s of %s..%s", pyG(number(r.Offset)), pyG(number(r.Min)), pyG(number(r.Max)))
	}
	return fmt.Sprintf(" after scrolling %d page(s), stopped at %s%s", r.Pages, why, where)
}

// pyG is Python's %g.
func pyG(v float64) string { return strconv.FormatFloat(v, 'g', 6, 64) }
