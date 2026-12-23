package guest

import (
	"bytes"
	"encoding/json"
	"errors"
	"frostline/adapters/guest/validated"
	"io"
	"math"
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/domain/observe"
)

const (
	maxJSONDepth  = 32
	maxReplyBytes = 4 << 20
	maxNodes      = observe.MaxRefTreeNodes
	maxCoordinate = 1 << 24
)

// ErrInvalidTree means an observer reply failed accessibility validation.
var ErrInvalidTree = errors.New("invalid guest accessibility tree")

type treeWire struct {
	Alert   *observe.SystemAlert `json:"system_alert"`
	Status  string               `json:"status"`
	Nodes   []json.RawMessage    `json:"nodes"`
	Windows []observe.Window     `json:"windows"`
	// The observer says when it cut the read at its limits (soak 11-25, B18). Truncated is 1 or 0 from this observer, true or
	// false from another; the rest are small counts. All are advice for the reply's words: a field of the wrong type is ignored
	// and never fails the tree.
	Truncated      json.RawMessage `json:"truncated"`
	CapNodes       json.RawMessage `json:"cap_nodes"`
	CapVisited     json.RawMessage `json:"cap_visited"`
	FrontmostNodes json.RawMessage `json:"frontmost_nodes"`
	slowWire
}

// slowWire is how the observer says that it left out a part of the app that answered too slowly: how many it skipped, and whether
// there was no time for all of the others.
type slowWire struct {
	Skipped   json.RawMessage `json:"ax_skipped"`
	OutOfTime json.RawMessage `json:"ax_budget_hit"`
	Names     json.RawMessage `json:"ax_slow"`     // the classes of the skipped ones, sorted
	RetryMS   json.RawMessage `json:"ax_retry_ms"` // until all of them are read again; an older observer does not say
	Rest      json.RawMessage `json:"ax_rest"`     // only what the reader's last look had no time for
}

// maxSlowNames is how many names of slow parts are kept from one reply.
const maxSlowNames = 16

// cut is what was left out, or nil when nothing was.
func (w *slowWire) cut() *observe.TreeCut {
	skipped, _ := smallCount(w.Skipped)
	cut := &observe.TreeCut{Slow: skipped > 0, Unfinished: flagged(w.OutOfTime), Rest: flagged(w.Rest)}
	if !cut.Slow {
		if !cut.Unfinished && !cut.Rest {
			return nil
		}
		return cut
	}
	if ms, ok := smallCount(w.RetryMS); ok {
		cut.RetryS = max(1, (ms+999)/1000)
	}
	var names []string
	if len(w.Names) == 0 || json.Unmarshal(w.Names, &names) != nil {
		return cut
	}
	for i, name := range names {
		if name = observe.TerminalText(name); name != "" && i < maxSlowNames {
			cut.Parts = append(cut.Parts, name)
		}
	}
	return cut
}

// flagged reads 1 or true.
func flagged(raw json.RawMessage) bool {
	if n, ok := smallCount(raw); ok {
		return n == 1
	}
	var flag bool
	return json.Unmarshal(raw, &flag) == nil && flag
}

// ValidateTree checks an observer payload and issues an immutable tree.
//
// The payload as a whole must be bounded, valid UTF-8, strict JSON (no
// duplicate or case-colliding keys, bounded depth), and report status ok:
// anything else is ErrInvalidTree. Inside it, one odd node never rejects the
// rest, because the legacy reader tolerated them. A node that cannot be read
// or used is skipped, and a node whose frame or center has the wrong length is
// normalized the way the legacy reader treated it; each case is recorded in
// the tree's Skipped list. Duplicate IDs, a parent that is missing or listed
// after its child, and a negative size are kept as they are: the consumers use
// a bounded ancestry walk and last-wins ID lookup.
func ValidateTree(data []byte) (validated.Validated[validated.Tree], error) {
	tree, err := decodeTree(data)
	if err != nil {
		return validated.Validated[validated.Tree]{}, err
	}
	return validated.MintTree(tree.Nodes, tree.Alert, tree.Skipped, tree.Cut, tree.Windows, data), nil
}

type decodedTree struct {
	Alert   *observe.SystemAlert
	Cut     *observe.TreeCut
	Nodes   []observe.Node
	Skipped []observe.SkippedNode
	Windows []observe.Window
}

// smallCount reads a count the observer reports for the reply's words: a JSON integer from 0 to a million, else false.
func smallCount(raw json.RawMessage) (int, bool) {
	var v int
	if len(raw) == 0 || string(raw) == "null" || json.Unmarshal(raw, &v) != nil || v < 0 || v > 1_000_000 {
		return 0, false
	}
	return v, true
}

// treeCut is the observer's report of what it left out, or nil for a whole read. truncated: 1 or true.
func treeCut(wire *treeWire) *observe.TreeCut {
	slow := wire.cut()
	if !flagged(wire.Truncated) {
		return slow
	}
	cut := &observe.TreeCut{Limits: true}
	if slow != nil {
		cut.Slow, cut.Unfinished, cut.Rest, cut.Parts, cut.RetryS = slow.Slow, slow.Unfinished, slow.Rest, slow.Parts, slow.RetryS
	}
	cut.CapNodes, _ = smallCount(wire.CapNodes)
	cut.CapVisited, _ = smallCount(wire.CapVisited)
	if kept, ok := smallCount(wire.FrontmostNodes); ok {
		cut.Frontmost = &kept
	}
	return cut
}

func decodeTree(data []byte) (decodedTree, error) {
	var wire treeWire
	if len(data) > maxReplyBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil || wire.Status != "ok" || len(wire.Nodes) > maxNodes {
		return decodedTree{}, ErrInvalidTree
	}
	tree := decodedTree{Alert: wire.Alert, Cut: treeCut(&wire)}
	if tree.Alert != nil {
		if len(tree.Alert.Buttons) > 64 || tree.Alert.Serial >= 1<<53 {
			return decodedTree{}, ErrInvalidTree
		}
		tree.Alert.Title = observe.TerminalText(tree.Alert.Title)
		tree.Alert.Message = observe.TerminalText(tree.Alert.Message)
		for i, title := range tree.Alert.Buttons {
			tree.Alert.Buttons[i] = observe.TerminalText(title)
		}
	}
	tree.Nodes, tree.Skipped = decodeNodes(wire.Nodes)
	tree.Windows = checkedWindows(wire.Windows)
	return tree, nil
}

// decodeNodes reads the nodes of a reply, one by one: a node that cannot be read or used is skipped and recorded.
func decodeNodes(raws []json.RawMessage) ([]observe.Node, []observe.SkippedNode) {
	nodes := make([]observe.Node, 0, len(raws))
	var skipped []observe.SkippedNode
	for i, raw := range raws {
		var node observe.Node
		if len(raw) == 0 || raw[0] != '{' || json.Unmarshal(raw, &node) != nil {
			skipped = append(skipped, observe.SkippedNode{Index: i, ID: -1, Reason: observe.SkipMalformed, Dropped: true})
			continue
		}
		node.Raw = raw
		if !inRange(node.Frame) || !inRange(node.Center) {
			skipped = append(skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCoordinateRange, Dropped: true})
			continue
		}
		switch {
		case len(node.Center) == 1:
			skipped = append(skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCenterArity, Dropped: true})
			continue
		case len(node.Center) > 2:
			node.Center = node.Center[:2] // the legacy reader used the first two
			skipped = append(skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCenterArity})
		}
		if len(node.Frame) != 0 && len(node.Frame) != 4 {
			node.Frame = nil // the legacy reader treated a frame of the wrong length as none
			skipped = append(skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipFrameArity})
		}
		nodes = append(nodes, node)
	}
	return nodes, skipped
}

// maxWindows bounds the windows one reply may list.
const maxWindows = 256

// checkedWindows keeps the windows whose coordinates are in range (a window of the wrong frame length stays: its readers
// check the length).
func checkedWindows(windows []observe.Window) []observe.Window {
	var out []observe.Window
	for i := range windows {
		if len(out) == maxWindows {
			break
		}
		if inRange(windows[i].Frame) {
			out = append(out, windows[i])
		}
	}
	return out
}

// inRange reports whether every coordinate is within the accepted magnitude.
// JSON cannot carry NaN, and numbers that overflow float64 fail node decoding.
func inRange(values []float64) bool {
	for _, value := range values {
		if math.Abs(value) > maxCoordinate {
			return false
		}
	}
	return true
}

func foldJSONKey(key string) string {
	return strings.Map(func(r rune) rune {
		for {
			next := unicode.SimpleFold(r)
			if next <= r {
				return next
			}
			r = next
		}
	}, key)
}

func strictJSON(data []byte) bool {
	parser := json.NewDecoder(bytes.NewReader(data))
	parser.UseNumber()
	if !validValue(parser, 0) {
		return false
	}
	_, err := parser.Token()
	return errors.Is(err, io.EOF)
}

func validValue(parser *json.Decoder, depth int) bool {
	if depth > maxJSONDepth {
		return false
	}
	token, err := parser.Token()
	if err != nil {
		return false
	}
	delim, composite := token.(json.Delim)
	if !composite {
		// A number outside float64 fails the decode of the node that holds it,
		// not the whole payload.
		return true
	}
	switch delim {
	case '{':
		seen := make(map[string]struct{})
		for parser.More() {
			keyToken, keyErr := parser.Token()
			key, ok := keyToken.(string)
			if keyErr != nil || !ok {
				return false
			}
			// encoding/json also matches field names case-insensitively.
			key = foldJSONKey(key)
			if _, duplicate := seen[key]; duplicate || !validValue(parser, depth+1) {
				return false
			}
			seen[key] = struct{}{}
		}
	case '[':
		for parser.More() {
			if !validValue(parser, depth+1) {
				return false
			}
		}
	default:
		return false
	}
	_, err = parser.Token()
	return err == nil
}
