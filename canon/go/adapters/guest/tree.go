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
	Alert  *observe.SystemAlert `json:"system_alert"`
	Status string               `json:"status"`
	Nodes  []json.RawMessage    `json:"nodes"`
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
	return validated.MintTree(tree.Nodes, tree.Alert, tree.Skipped), nil
}

type decodedTree struct {
	Alert   *observe.SystemAlert
	Nodes   []observe.Node
	Skipped []observe.SkippedNode
}

func decodeTree(data []byte) (decodedTree, error) {
	var wire treeWire
	if len(data) > maxReplyBytes || !utf8.Valid(data) || !strictJSON(data) || json.Unmarshal(data, &wire) != nil || wire.Status != "ok" || len(wire.Nodes) > maxNodes {
		return decodedTree{}, ErrInvalidTree
	}
	tree := decodedTree{Alert: wire.Alert, Nodes: make([]observe.Node, 0, len(wire.Nodes))}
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
	for i, raw := range wire.Nodes {
		var node observe.Node
		if len(raw) == 0 || raw[0] != '{' || json.Unmarshal(raw, &node) != nil {
			tree.Skipped = append(tree.Skipped, observe.SkippedNode{Index: i, ID: -1, Reason: observe.SkipMalformed, Dropped: true})
			continue
		}
		if !inRange(node.Frame) || !inRange(node.Center) {
			tree.Skipped = append(tree.Skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCoordinateRange, Dropped: true})
			continue
		}
		switch {
		case len(node.Center) == 1:
			tree.Skipped = append(tree.Skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCenterArity, Dropped: true})
			continue
		case len(node.Center) > 2:
			node.Center = node.Center[:2] // the legacy reader used the first two
			tree.Skipped = append(tree.Skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipCenterArity})
		}
		if len(node.Frame) != 0 && len(node.Frame) != 4 {
			node.Frame = nil // the legacy reader treated a frame of the wrong length as none
			tree.Skipped = append(tree.Skipped, observe.SkippedNode{Index: i, ID: node.ID, Reason: observe.SkipFrameArity})
		}
		tree.Nodes = append(tree.Nodes, node)
	}
	return tree, nil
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
