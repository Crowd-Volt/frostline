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
		for _, name := range []string{other.Label, other.Text, observe.ReceiverName(other.Class)} {
			if name != "" {
				return observe.TerminalText(name), frame
			}
		}
	}
	return observe.TerminalText(observe.ReceiverName(rec.Cls)), frame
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

// Hit is the observer's answer to the hit test for one node: whether a touch at its centre reaches it, and, when it does not,
// the node (index in the tree) or the class of the view that takes it.
type Hit struct {
	Hit   *bool
	By    *int64
	ByCls string
}

// NodesAt lists the visible nodes whose frame holds the point (x, y): the ones a touch there can land on, which is all the hit
// test needs to be asked about to say what covers the point.
func (t Tree) NodesAt(x, y float64) []observe.NodeID {
	var ids []observe.NodeID
	for i := range t.nodes {
		n := &t.nodes[i]
		if n.Visible == nil || !*n.Visible || len(n.Frame) != 4 || n.Synthetic != "" || n.Hit != nil {
			continue
		}
		f := n.Frame
		if x >= f[0] && x < f[0]+f[2] && y >= f[1] && y < f[1]+f[3] {
			ids = append(ids, n.ID)
		}
	}
	return ids
}

// WithHits is the tree with the hit test's answers set on its nodes as the observer's own hit pass writes them (hit, hit_by,
// hit_by_cls), for a tree that was read without that pass. Nodes the answers do not name are left as they are.
func (t Tree) WithHits(answers map[observe.NodeID]Hit) Tree {
	out := t
	out.nodes = slices.Clone(t.nodes)
	for i := range out.nodes {
		n := &out.nodes[i]
		answer, ok := answers[n.ID]
		if !ok || answer.Hit == nil {
			continue
		}
		hit := *answer.Hit
		n.Hit = &hit
		fields := map[string]json.RawMessage{}
		if len(n.Raw) > 0 && json.Unmarshal(n.Raw, &fields) != nil {
			continue
		}
		fields["hit"], _ = json.Marshal(hit)
		if answer.By != nil {
			fields["hit_by"], _ = json.Marshal(*answer.By)
		}
		if answer.ByCls != "" {
			fields["hit_by_cls"], _ = json.Marshal(answer.ByCls)
		}
		if raw, err := json.Marshal(fields); err == nil {
			n.Raw = raw
		}
	}
	return out
}
