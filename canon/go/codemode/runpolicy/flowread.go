package runpolicy

import (
	"errors"
	"strings"
)

// FlowNode is one value of a flow file as the flow engine reads it (YAML 1.1, PyYAML's SafeLoader): a text, a list or a mapping in the
// file's own order.
type FlowNode struct {
	Text   string
	Keys   []string
	Values []*FlowNode // one for each key
	Items  []*FlowNode
	List   bool
	Map    bool
	Null   bool
}

// maxFlowNodes bounds the values one file makes: aliases share nodes, and a small file could name millions.
const maxFlowNodes = 100_000

// ErrFlowFile is a flow file that is not readable, or that repeats itself without end.
var ErrFlowFile = errors.New("the flow is not readable YAML")

// ReadFlow reads a flow file's documents: its header, if it has one, and its commands.
func ReadFlow(text string) ([]*FlowNode, error) {
	documents, err := loadAll(text)
	if err != nil {
		return nil, ErrFlowFile
	}
	left := maxFlowNodes
	out := make([]*FlowNode, 0, len(documents))
	for _, d := range documents {
		n, ok := flowNode(d, &left, 0)
		if !ok {
			return nil, ErrFlowFile
		}
		out = append(out, n)
	}
	return out, nil
}

func flowNode(value any, left *int, depth int) (*FlowNode, bool) {
	if *left--; *left < 0 || depth > 64 {
		return nil, false
	}
	switch v := value.(type) {
	case nil:
		return &FlowNode{Null: true}, true
	case pyStr:
		return &FlowNode{Text: string(v)}, true
	case pyScalar:
		if v.hash == "none" {
			return &FlowNode{Null: true}, true
		}
		if number, is := strings.CutPrefix(v.hash, "num:"); is {
			return &FlowNode{Text: number}, true // true is 1 and false is 0, as Python has them
		}
		_, text, _ := strings.Cut(v.hash, "\x00")
		return &FlowNode{Text: text}, true
	case *pyList:
		n := &FlowNode{List: true}
		for _, item := range v.items {
			c, ok := flowNode(item, left, depth+1)
			if !ok {
				return nil, false
			}
			n.Items = append(n.Items, c)
		}
		return n, true
	case *pyDict:
		n := &FlowNode{Map: true}
		for i, key := range v.keys {
			k, isKey := flowNode(key, left, depth+1)
			c, ok := flowNode(v.values[i], left, depth+1)
			if !isKey || !ok || k.List || k.Map {
				return nil, false
			}
			n.Keys, n.Values = append(n.Keys, k.Text), append(n.Values, c)
		}
		return n, true
	}
	return nil, false
}

// Get is a mapping's value for key, nil without one.
func (n *FlowNode) Get(key string) *FlowNode {
	if n == nil {
		return nil
	}
	for i, k := range n.Keys {
		if k == key {
			return n.Values[i]
		}
	}
	return nil
}
