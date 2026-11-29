package validated

import (
	"crypto/sha256"
	"encoding/json"
	"slices"
	"strings"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// Elements returns the visible framed elements in observation order, for hit testing. Names are terminal safe.
func (t Tree) Elements() []locator.Element {
	out := make([]locator.Element, 0, len(t.nodes))
	for i := range t.nodes {
		n := &t.nodes[i]
		if n.Visible == nil || !*n.Visible || len(n.Frame) != 4 {
			continue
		}
		name := n.Label
		if name == "" {
			name = n.Text
		}
		target := n.Button || name != ""
		if name == "" {
			name = n.Class
		}
		if n.Secure || n.IsSecure {
			name = n.Class
		}
		covered := n.Hit != nil && !*n.Hit
		element := locator.Element{Name: observe.TerminalText(name), Frame: [4]float64(n.Frame), Target: target, Covered: covered}
		if covered {
			element.CoveredBy, element.CoveredAt = t.receiver(n)
		}
		out = append(out, element)
	}
	return out
}

// receiver names what takes the touches at a covered node's centre, and where it is: the node the observer says receives them (the
// sheet, the floating button), else only the class of the view that does.
func (t Tree) receiver(n *observe.Node) (name string, frame *[4]float64) {
	var rec struct {
		By  *int   `json:"hit_by"`
		Cls string `json:"hit_by_cls"`
	}
	if json.Unmarshal(n.Raw, &rec) != nil {
		return "", nil
	}
	if rec.By != nil && *rec.By >= 0 && *rec.By < len(t.nodes) {
		other := &t.nodes[*rec.By]
		if len(other.Frame) == 4 {
			frame = &[4]float64{other.Frame[0], other.Frame[1], other.Frame[2], other.Frame[3]}
		}
		for _, name := range []string{other.Label, other.Text, other.Class} {
			if name != "" {
				return observe.TerminalText(name), frame
			}
		}
	}
	return observe.TerminalText(rec.Cls), frame
}

// Signature is Python's _tree_signature: the visible elements, what they say and where they are, in any order. The system
// status bar is left out, because its clock and signal labels change on their own. Only a hash of the raw strings leaves.
func (t Tree) Signature() [32]byte {
	bar := t.statusBar()
	entries := make([]string, 0, len(t.nodes))
	for i := range t.nodes {
		n := &t.nodes[i]
		if n.Visible == nil || !*n.Visible || bar[i] {
			continue
		}
		// Strings, numbers and booleans always encode.
		entry, _ := json.Marshal([]any{n.Label, n.Identifier, n.Text, n.Value, n.Frame, n.Disabled, n.Selected})
		entries = append(entries, string(entry))
	}
	slices.Sort(entries)
	return sha256.Sum256([]byte(strings.Join(entries, "\n")))
}

// statusBar marks the status-bar nodes by their index, with the rule of Python's status_bar_ids over the whole tree.
func (t Tree) statusBar() []bool {
	marked := make([]bool, len(t.nodes))
	anchored := false
	for i := range t.nodes {
		n := &t.nodes[i]
		if !statusBarNode(n) {
			continue
		}
		marked[i] = true
		name := n.Label
		if name == "" {
			name = n.Text
		}
		if statusBarClass.MatchString(n.Class) || !statusClock.MatchString(name) {
			anchored = true
		}
	}
	if !anchored {
		clear(marked)
	}
	return marked
}

// Interface returns the tree with every frame and centre in the interface points of orientation o on a display of the given
// size, as Python's nodes_to_interface. Portrait is the tree itself.
func (t Tree) Interface(display model.Geometry, o model.Orientation) Tree {
	if o == model.Portrait {
		return t
	}
	nodes := slices.Clone(t.nodes)
	for i := range nodes {
		n := &nodes[i]
		if f := n.Frame; len(f) == 4 {
			box := display.InterfaceBox(o, f[0], f[1], f[2], f[3])
			n.Frame = box[:]
		}
		if c := n.Center; len(c) == 2 {
			x, y := display.InterfacePoint(o, c[0], c[1])
			n.Center = []float64{x, y}
		}
	}
	t.nodes = nodes
	return t
}
