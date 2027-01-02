package atline

import (
	"regexp"
	"strings"
)

// Swift's own dump writes a value as a tree, two spaces a step, each line with a mark before it. This leaves the marks out, and what only
// SwiftUI and Combine need to keep a value: of `@Published var items` one wants to see the items.

type node struct {
	text string
	of   []*node
}

var (
	marked  = regexp.MustCompile("^( *)(?:[-▿▹] )?(.*)$")
	wrapped = regexp.MustCompile(`^_([^:]+): (?:Combine\.Published|SwiftUI\.(?:State|StateObject|ObservedObject|Binding))<.*>( #\d+)?$`)
	empty   = regexp.MustCompile(`^(.*): 0 elements$`)
)

func tidy(dump string) string {
	root := &node{}
	path := []*node{root}
	for line := range strings.SplitSeq(strings.TrimRight(dump, "\n"), "\n") {
		m := marked.FindStringSubmatch(line)
		deep := len(m[1])/2 + 1
		if deep > len(path) || m[2] == strings.TrimLeft(line, " ") && len(path) > 1 { // a text of several lines goes on
			last := path[len(path)-1]
			last.text += "\n" + line
			continue
		}
		one := &node{text: m[2]}
		path = append(path[:deep], one)
		path[deep-1].of = append(path[deep-1].of, one)
	}
	out := []string{}
	for _, one := range root.of {
		unwrap(one).write(&out, 0)
	}
	return strings.Join(out, "\n")
}

// unwrap is the node with the value in the place of what holds it.
func unwrap(n *node) *node {
	for i, one := range n.of {
		n.of[i] = unwrap(one)
	}
	if m := wrapped.FindStringSubmatch(n.text); m != nil {
		if v := held(n); v != nil {
			return &node{text: m[1] + ": " + afterName(v.text), of: v.of}
		}
	}
	if len(n.of) == 1 && strings.Contains(n.text, "Optional(") { // Optional("x") and below it some: "x"
		if some, ok := strings.CutPrefix(n.of[0].text, "some: "); ok {
			name, _, named := strings.Cut(n.text, ": Optional(")
			if named {
				some = name + ": " + some
			}
			return &node{text: some, of: n.of[0].of}
		}
	}
	if m := empty.FindStringSubmatch(n.text); m != nil {
		n.text = m[1] + ": empty"
	}
	return n
}

func afterName(text string) string {
	if _, value, ok := strings.Cut(text, ": "); ok {
		return value
	}
	return text
}

// held is where Published and State keep the value.
func held(n *node) *node {
	for _, one := range n.of {
		name, _, _ := strings.Cut(one.text, ": ")
		switch name {
		case "currentValue", "_value", "wrappedValue":
			return one
		case "_location", "lock":
			continue
		}
		if name == "value" && len(n.of) == 1 {
			return one
		}
		if v := held(one); v != nil {
			return v
		}
	}
	return nil
}

func (n *node) write(out *[]string, deep int) {
	*out = append(*out, strings.Repeat("  ", deep)+n.text)
	for _, one := range n.of {
		one.write(out, deep+1)
	}
}
