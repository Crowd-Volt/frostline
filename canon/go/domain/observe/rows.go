package observe

import (
	"cmp"
	"errors"
	"fmt"
	"math"
	"slices"

	"frostline/domain/model"
)

// RefRow is the disk representation consumed by the legacy tap and type paths.
type RefRow struct {
	RefTraits
	Label       *string    `json:"label"`
	Role        string     `json:"role"`
	Base        string     `json:"base"`
	Ref         string     `json:"ref"`
	Description string     `json:"desc,omitempty"`
	Frame       []float64  `json:"f"`
	Center      [2]float64 `json:"c"`
}

// RefTraits are optional accessibility annotations shared by disk and CLI rows.
type RefTraits struct {
	Checked     *bool  `json:"checked,omitempty"`
	Value       string `json:"value,omitempty"`
	Placeholder string `json:"placeholder,omitempty"`
	Selected    bool   `json:"selected,omitempty"`
	Heading     bool   `json:"heading,omitempty"`
	Keyboard    bool   `json:"keyboard,omitempty"`
}

// RefFrame is one generation of the host-owned rows.json.
type RefFrame struct {
	Rows       map[string]RefRow `json:"rows"`
	Scope      string            `json:"scope"`
	Time       float64           `json:"t"`
	Generation uint64            `json:"gen"`
	Active     bool              `json:"active"`
}

// MaxRefTreeNodes bounds reference projection to the accepted AX tree size.
const MaxRefTreeNodes = 50_000

// MaxRefRows is the most rows one saved frame carries.
const MaxRefRows = 200

// ErrRefTreeTooLarge reports that the tree cannot be projected into refs.
var ErrRefTreeTooLarge = errors.New("accessibility tree exceeds the reference node limit")

// BuildRefRows projects a checked tree into generation-pinned rows.
func BuildRefRows(nodes []Node, opts LabelOptions, scope string, gen uint64) ([]RefRow, error) {
	if len(nodes) > MaxRefTreeNodes {
		return nil, ErrRefTreeTooLarge
	}
	width, height := opts.Width, opts.Height
	if opts.Orientation == model.LandscapeRight || opts.Orientation == model.LandscapeLeft {
		width, height = height, width
	}
	rows := make([]RefRow, 0, len(nodes))
	seen := make(map[labelKey]bool)
	byID := make(map[NodeID]*Node, len(nodes))
	for i := range nodes {
		byID[nodes[i].ID] = &nodes[i]
	}
	for i := range nodes {
		n := orientLabelNode(&nodes[i], opts)
		if n.Visible != nil && !*n.Visible || len(n.Center) != 2 {
			continue
		}
		x, y := n.Center[0], n.Center[1]
		if x < 0 || x > float64(width) || y < 0 || y > float64(height) {
			continue
		}
		name := n.Label
		if name == "" {
			name = n.Text
		}
		if name == "" {
			name = n.Identifier
		}
		secure := n.Secure || n.IsSecure
		role := nodeRole(&n)
		if role == "text" && (name == "" || secure) {
			continue
		}
		if name == "" && (len(n.Frame) != 4 || n.Frame[2] < 10 || n.Frame[3] < 10 ||
			n.Frame[2] > float64(width)*.9 && n.Frame[3] > float64(height)*.5) {
			continue
		}
		if secure {
			name = SecureFieldLabel
		}
		name = truncateLabel(name)
		key := labelKey{name: name, x: int(x), y: int(y)}
		if seen[key] {
			continue
		}
		seen[key] = true
		traits := RefTraits{Selected: n.Selected, Heading: n.Heading || n.Header,
			Keyboard: refKeyboard(&n, byID), Checked: copyVisible(n.Checked)}
		if !secure {
			if n.Value != name {
				traits.Value = truncateLabel(n.Value)
			}
			traits.Placeholder = truncateLabel(n.Placeholder)
		}
		row := RefRow{RefTraits: traits, Role: role, Center: [2]float64{roundPoint(x), roundPoint(y)}}
		if name != "" {
			row.Label = &name
		}
		if len(n.Frame) == 4 {
			row.Frame = make([]float64, 4)
			for j, coordinate := range n.Frame {
				row.Frame[j] = roundPoint(coordinate)
			}
		}
		rows = append(rows, row)
	}
	centers := make(map[[2]int][][2]float64)
	for i := range rows {
		row := &rows[i]
		if row.Label != nil {
			cell := refCell(row.Center)
			centers[cell] = append(centers[cell], row.Center)
		}
	}
	ordered := make([]int, len(rows))
	for i := range ordered {
		ordered[i] = i
	}
	slices.SortStableFunc(ordered, func(i, j int) int {
		a, b := &rows[i], &rows[j]
		if rank := cmp.Compare(math.RoundToEven(a.Center[1]/8), math.RoundToEven(b.Center[1]/8)); rank != 0 {
			return rank
		}
		return cmp.Compare(a.Center[0], b.Center[0])
	})
	filtered := make([]RefRow, 0, min(MaxRefRows, len(rows)))
	for _, i := range ordered {
		row := &rows[i]
		if !refRoleAllowed(scope, row.Role) {
			continue
		}
		if row.Label == nil {
			if refHasTwin(row.Center, centers) {
				continue
			}
			row.Description = describeRef(row, rows, width, height)
		}
		row.Base = fmt.Sprintf("@e%d", len(filtered)+1)
		row.Ref = fmt.Sprintf("%s~s%d", row.Base, gen)
		filtered = append(filtered, *row)
		if len(filtered) == MaxRefRows {
			break
		}
	}

	return filtered, nil
}

func refCell(center [2]float64) [2]int {
	return [2]int{int(center[0] / 3), int(center[1] / 3)}
}

func refHasTwin(center [2]float64, centers map[[2]int][][2]float64) bool {
	cell := refCell(center)
	for dy := -1; dy <= 1; dy++ {
		for dx := -1; dx <= 1; dx++ {
			for _, point := range centers[[2]int{cell[0] + dx, cell[1] + dy}] {
				if math.Abs(center[0]-point[0]) <= 3 && math.Abs(center[1]-point[1]) <= 3 {
					return true
				}
			}
		}
	}
	return false
}

func describeRef(row *RefRow, rows []RefRow, w, h int) string {
	desc := fmt.Sprintf("unlabeled %s %gx%g, %s", row.Role, row.Frame[2], row.Frame[3], refLocation(row.Center, w, h))
	var nearest *string
	distance := math.Inf(1)
	for i := range rows {
		other := &rows[i]
		if other.Label == nil {
			continue
		}
		dx, dy := other.Center[0]-row.Center[0], other.Center[1]-row.Center[1]
		if d := dx*dx + dy*dy; d < distance {
			nearest, distance = other.Label, d
		}
	}
	if nearest != nil && distance <= 160*160 {
		name := []rune(*nearest)
		desc += ", near '" + string(name[:min(30, len(name))]) + "'"
	}
	return desc
}

func refKeyboard(node *Node, byID map[NodeID]*Node) bool {
	for depth := 0; node != nil && depth < 32; depth++ {
		if node.Keyboard || containsAny(node.Class, "UIKB", "UIKeyboard", "UIRemoteKeyboard", "TUIPrediction", "UIInputSetContainer", "UIInputSetHost") {
			return true
		}
		if node.Parent < 0 || node.Parent == node.ID {
			break
		}
		node = byID[node.Parent]
	}
	return false
}

func refRoleAllowed(scope, role string) bool {
	switch scope {
	case "buttons":
		return role == "button" || role == "tab" || role == "switch" || role == "link"
	case "fields":
		return role == "field"
	case "text":
		return role == "text"
	default:
		return scope == "all" || scope == "full"
	}
}

func refLocation(center [2]float64, w, h int) string {
	vertical, horizontal := "", ""
	switch {
	case center[1] < float64(h)/3:
		vertical = "top"
	case center[1] > float64(h)*2/3:
		vertical = "bottom"
	}
	switch {
	case center[0] < float64(w)/3:
		horizontal = "left"
	case center[0] > float64(w)*2/3:
		horizontal = "right"
	}
	switch {
	case vertical == "" && horizontal == "":
		return "center"
	case vertical == "":
		return horizontal
	case horizontal == "":
		return vertical
	default:
		return vertical + " " + horizontal
	}
}
