package observe

import (
	"slices"
	"strings"
)

// SecureFieldLabel is the label a row of a secure text field carries: its own label, value and placeholder never leave.
const SecureFieldLabel = "<secure field>"

// LabelMatch is the visible evidence shared by find and wait-for.
type LabelMatch struct {
	Label     string    `json:"label"`
	Class     string    `json:"cls"`
	Process   string    `json:"process,omitempty"`
	Synthetic string    `json:"-"`
	Center    []float64 `json:"c"`
	Frame     []float64 `json:"f"`
	ID        NodeID    `json:"i"`
	Button    bool      `json:"button"`
}

// MatchLabels returns visible matches without giving the caller mutable tree
// geometry or exposing the contents of a secure field.
func MatchLabels(nodes []Node, label string, contains bool, opts LabelOptions) []LabelMatch {
	want := FoldLabel(label)
	out := make([]LabelMatch, 0)
	for i := range nodes {
		node := &nodes[i]
		if node.Visible == nil || !*node.Visible || len(node.Center) != 2 || !matchesNode(node, want, contains) {
			continue
		}
		upright := orientLabelNode(node, opts)
		name := node.Label
		if name == "" {
			name = node.Text
		}
		if node.Secure || node.IsSecure {
			name = SecureFieldLabel
		}
		out = append(out, LabelMatch{Label: name, Class: node.Class, Process: node.Process,
			Synthetic: node.Synthetic, Center: slices.Clone(upright.Center), Frame: slices.Clone(upright.Frame),
			ID: node.ID, Button: node.Button})
	}
	return out
}

func matchesNode(node *Node, want string, contains bool) bool {
	secureWanted := strings.EqualFold(want, SecureFieldLabel)
	if secureWanted || node.Secure || node.IsSecure {
		return secureWanted && (node.Secure || node.IsSecure)
	}
	for _, name := range []string{node.Label, node.Text, node.Identifier} {
		if name == "" {
			continue
		}
		folded := FoldLabel(name)
		if folded == want || contains && strings.Contains(folded, want) {
			return true
		}
	}
	return false
}
