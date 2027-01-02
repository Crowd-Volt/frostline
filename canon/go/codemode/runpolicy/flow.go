package runpolicy

import (
	"errors"
	"fmt"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"

	"frostline/codemode/runpolicy/internal/yaml"
	"frostline/domain/lazyre"
)

// PipedFlowRefusal is why a flow may not run in a piped session (frostline_run_policy.piped_flow_refusal): refused false when it
// may. Only a check's own text reaches the box, so a `runFlow:` or `retry:` file could name nothing but a file already on the box,
// and the flow engine opens it wherever it points. Inline `commands:` stay. The flow is read as the engine reads it, with PyYAML's
// SafeLoader: libyaml's parser (the one PyYAML's follows), then SafeLoader's composer and constructor below, so both see the same
// document.
func PipedFlowRefusal(text string) (why string, refused bool) {
	documents, err := loadAll(text)
	if errors.Is(err, errMerged) {
		return fmt.Sprintf("the flow's merge keys (<<) make more than %d pairs: merge fewer mappings", maxMergedPairs), true
	}
	if err != nil {
		return "the flow is not readable YAML", true
	}
	pending := documents
	seen := map[any]bool{} // aliases share nodes, and may form a cycle
	for len(pending) > 0 {
		node := pending[len(pending)-1]
		pending = pending[:len(pending)-1]
		switch n := node.(type) {
		case *pyDict:
			if seen[n] {
				continue
			}
			seen[n] = true
			for _, command := range []string{"addMedia", "runScript", "assertScreenshot"} {
				if _, found := n.get(pyStr(command)); found {
					return command + " cannot open a file through a remote `frostline mcp`: only this check's text is on the box. " +
						"Run the flow with `frostline test flow` beside its files", true
				}
			}
			for _, command := range []string{"runFlow", "retry"} {
				argument, found := n.get(pyStr(command))
				if !found {
					continue // node.get(command, {}): an empty object
				}
				if inner, isDict := argument.(*pyDict); !isDict || inner.has(pyStr("file")) {
					return fmt.Sprintf("%s cannot open a file through a remote `frostline mcp`: only this check's text is on the box. "+
						"Use %s: {commands: [...]}", command, command), true
				}
			}
			pending = append(pending, n.keys...)
			pending = append(pending, n.values...)
		case *pyList:
			if seen[n] {
				continue
			}
			seen[n] = true
			pending = append(pending, n.items...)
		}
	}
	return "", false
}

// The values SafeLoader constructs, as far as the walk tells them apart: a dict (insertion-ordered), a list (a tuple of !!pairs or
// !!omap too), a set (never walked), a str, and any other scalar.
type (
	pyStr  string
	pyList struct{ items []any }
	pySet  struct{ dict *pyDict }
	// pyScalar is a hashable value that is not a str: hash is what Python's == would compare (the tag and the text).
	pyScalar struct{ hash string }
	pyDict   struct {
		index  map[string]int
		keys   []any
		values []any
	}
)

func newDict() *pyDict { return &pyDict{index: map[string]int{}} }

// hashOf is a hashable key's identity in a dict; false for a container (Python's unhashable key).
func hashOf(key any) (string, bool) {
	switch k := key.(type) {
	case pyStr:
		return "s:" + string(k), true
	case pyScalar:
		return "o:" + k.hash, true
	}
	return "", false
}

// set is mapping[key] = value: a new key goes last, a key already there keeps its place and takes the value.
func (d *pyDict) set(key any, hash string, value any) {
	if i, ok := d.index[hash]; ok {
		d.values[i] = value
		return
	}
	d.index[hash] = len(d.keys)
	d.keys = append(d.keys, key)
	d.values = append(d.values, value)
}

func (d *pyDict) get(key pyStr) (any, bool) {
	h, _ := hashOf(key)
	i, ok := d.index[h]
	if !ok {
		return nil, false
	}
	return d.values[i], true
}

func (d *pyDict) has(key pyStr) bool {
	_, ok := d.get(key)
	return ok
}

// ---------------------------------------------------------------------------------------------------------------- composer

const (
	tagPrefix    = "tag:yaml.org,2002:"
	tagStr       = tagPrefix + "str"
	tagSeq       = tagPrefix + "seq"
	tagMap       = tagPrefix + "map"
	tagMerge     = tagPrefix + "merge"
	tagValue     = tagPrefix + "value"
	maxFlowDepth = 1000 // nesting PyYAML's recursive composer survives about half of; deeper is refused, never read
	// maxMergedPairs bounds the pairs merge keys copy in one document. Aliases share nodes, so each `<<: [*a, *a]` level doubles
	// them: under 1 KB of YAML would ask for gigabytes of the long-lived `frostline mcp`. A real flow merges a few.
	maxMergedPairs = 100_000
)

var (
	errFlow   = errors.New("not a SafeLoader document")
	errMerged = fmt.Errorf("%w: merge keys make too many pairs", errFlow)
)

type nodeKind int

const (
	scalarNode nodeKind = iota
	sequenceNode
	mappingNode
)

// node is a composed YAML node (yaml.nodes): a scalar's text, a sequence's items or a mapping's pairs, and its resolved tag.
type node struct {
	tag   string
	value string
	items []*node
	pairs []pair
	kind  nodeKind
}

type pair struct{ key, value *node }

// composer is yaml.composer.Composer over the parser's events.
type composer struct {
	anchors map[string]*node
	events  []yaml.Event
	at      int
}

func (c *composer) next() yaml.Event {
	e := c.events[c.at]
	c.at++
	return e
}

func (c *composer) peek() yaml.Kind { return c.events[c.at].Kind }

// loadAll is list(yaml.load_all(text, Loader=yaml.SafeLoader)): every document's constructed value, or an error.
func loadAll(text string) ([]any, error) {
	events, err := yaml.Events(text)
	if err != nil {
		return nil, err
	}
	c := &composer{events: events}
	c.next() // StreamStart
	var documents []any
	for c.peek() != yaml.StreamEnd {
		c.next() // DocumentStart
		c.anchors = map[string]*node{}
		root, err := c.compose(0)
		if err != nil {
			return nil, err
		}
		c.next() // DocumentEnd
		data, err := constructDocument(root)
		if err != nil {
			return nil, err
		}
		documents = append(documents, data)
	}
	return documents, nil
}

// compose is compose_node: an alias is its anchor's node (an anchor is known from its node's start, so a node may hold itself);
// an undefined alias and an anchor defined twice in one document are errors.
func (c *composer) compose(depth int) (*node, error) {
	if depth > maxFlowDepth {
		return nil, fmt.Errorf("%w: nested too deep", errFlow)
	}
	event := c.next()
	if event.Kind == yaml.Alias {
		n, ok := c.anchors[event.Anchor]
		if !ok {
			return nil, fmt.Errorf("%w: found undefined alias %q", errFlow, event.Anchor)
		}
		return n, nil
	}
	if event.Anchor != "" {
		if _, ok := c.anchors[event.Anchor]; ok {
			return nil, fmt.Errorf("%w: found duplicate anchor %q", errFlow, event.Anchor)
		}
	}
	n := &node{tag: event.Tag}
	switch event.Kind {
	case yaml.Scalar:
		n.kind, n.value = scalarNode, event.Value
		if n.tag == "" || n.tag == "!" {
			n.tag = tagStr
			if event.PlainImplicit {
				n.tag = resolveScalar(event.Value)
			}
		}
	case yaml.SequenceStart, yaml.MappingStart:
		n.kind, n.tag = sequenceNode, defaultTag(event.Tag, tagSeq)
		if event.Kind == yaml.MappingStart {
			n.kind, n.tag = mappingNode, defaultTag(event.Tag, tagMap)
		}
	case yaml.StreamStart, yaml.StreamEnd, yaml.DocumentStart, yaml.DocumentEnd, yaml.Alias, yaml.SequenceEnd, yaml.MappingEnd:
		return nil, fmt.Errorf("%w: unexpected event", errFlow)
	}
	if event.Anchor != "" {
		c.anchors[event.Anchor] = n
	}
	if err := c.composeChildren(n, depth); err != nil {
		return nil, err
	}
	return n, nil
}

func (c *composer) composeChildren(n *node, depth int) error {
	switch n.kind {
	case sequenceNode:
		for c.peek() != yaml.SequenceEnd {
			item, err := c.compose(depth + 1)
			if err != nil {
				return err
			}
			n.items = append(n.items, item)
		}
		c.next()
	case mappingNode:
		for c.peek() != yaml.MappingEnd {
			key, err := c.compose(depth + 1)
			if err != nil {
				return err
			}
			value, err := c.compose(depth + 1)
			if err != nil {
				return err
			}
			n.pairs = append(n.pairs, pair{key, value})
		}
		c.next()
	case scalarNode:
	}
	return nil
}

// implicitResolvers are yaml.resolver.Resolver's, by the first character of a plain scalar, in the order they were added
// (bool, float, int, merge, null, timestamp, value). Python's `$` also matches before a final newline.
//
//nolint:gochecknoglobals // a constant table of compiled patterns
var implicitResolvers = func() map[string][]resolver {
	add := func(table map[string][]resolver, tag, pattern, first string) {
		r := resolver{tag: tagPrefix + tag, pattern: lazyre.New(`^(?:` + pattern + `)\n?$`)}
		for _, ch := range first {
			table[string(ch)] = append(table[string(ch)], r)
		}
	}
	table := map[string][]resolver{}
	add(table, "bool", `yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF`, "yYnNtTfFoO")
	add(table, "float", `[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?`+
		`|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)`, "-+0123456789.")
	add(table, "int", `[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+`,
		"-+0123456789")
	add(table, "merge", `<<`, "<")
	add(table, "null", `~|null|Null|NULL|`, "~nN")
	table[""] = append(table[""], table["~"]...) // the empty plain scalar is null
	add(table, "timestamp", `[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]`+
		`|[0-9][0-9][0-9][0-9]-[0-9][0-9]?-[0-9][0-9]?(?:[Tt]|[ \t]+)[0-9][0-9]?:[0-9][0-9]:[0-9][0-9](?:\.[0-9]*)?`+
		`(?:[ \t]*(?:Z|[-+][0-9][0-9]?(?::[0-9][0-9])?))?`, "0123456789")
	add(table, "value", `=`, "=")
	return table
}()

type resolver struct {
	pattern *lazyre.Regexp
	tag     string
}

// resolveScalar is the tag of a plain scalar with no tag (Resolver.resolve with implicit[0]).
func resolveScalar(value string) string {
	first := ""
	for _, ch := range value {
		first = string(ch)
		break
	}
	for _, r := range implicitResolvers[first] {
		if r.pattern.MatchString(value) {
			return r.tag
		}
	}
	return tagStr
}

// ------------------------------------------------------------------------------------------------------------- constructor

// constructor is SafeConstructor for one document: one value per node, a collection made empty first and filled in a later
// round (its state generator), so a node may hold itself.
type constructor struct {
	made    map[*node]any
	pending []func() error
	unique  int
	merged  int // the pairs merge keys copied so far (maxMergedPairs)
}

func constructDocument(root *node) (any, error) {
	c := &constructor{made: map[*node]any{}}
	data, err := c.object(root)
	if err != nil {
		return nil, err
	}
	for len(c.pending) > 0 {
		round := c.pending
		c.pending = nil
		for _, fill := range round {
			if err := fill(); err != nil {
				return nil, err
			}
		}
	}
	return data, nil
}

// object is construct_object: the node's value by its tag.
func (c *constructor) object(n *node) (any, error) {
	if v, ok := c.made[n]; ok {
		return v, nil
	}
	v, err := c.build(n)
	if err != nil {
		return nil, err
	}
	c.made[n] = v
	return v, nil
}

func (c *constructor) build(n *node) (any, error) {
	switch strings.TrimPrefix(n.tag, tagPrefix) {
	case "seq":
		list := &pyList{}
		c.later(func() error {
			if n.kind != sequenceNode {
				return fmt.Errorf("%w: expected a sequence node", errFlow)
			}
			for _, item := range n.items {
				v, err := c.object(item)
				if err != nil {
					return err
				}
				list.items = append(list.items, v)
			}
			return nil
		})
		return list, nil
	case "map":
		dict := newDict()
		c.later(func() error { return c.mapping(n, dict) })
		return dict, nil
	case "set":
		set := &pySet{dict: newDict()}
		c.later(func() error { return c.mapping(n, set.dict) })
		return set, nil
	case "omap", "pairs":
		list := &pyList{}
		c.later(func() error { return c.pairs(n, list) })
		return list, nil
	}
	if n.kind != scalarNode || !strings.HasPrefix(n.tag, tagPrefix) {
		return nil, fmt.Errorf("%w: could not determine a constructor for the tag %q", errFlow, n.tag)
	}
	return c.scalar(n)
}

func (c *constructor) later(fill func() error) { c.pending = append(c.pending, fill) }

// scalar constructs a scalar node by its tag; an unknown tag (merge and value too, away from a key) has no constructor.
func (c *constructor) scalar(n *node) (any, error) {
	value := n.value
	var ok bool
	switch tag := strings.TrimPrefix(n.tag, tagPrefix); tag {
	case "str":
		return pyStr(value), nil
	case "null":
		return pyScalar{hash: "none"}, nil
	case "bool":
		switch strings.ToLower(value) {
		case "yes", "true", "on":
			return pyScalar{hash: "num:1"}, nil // True == 1
		case "no", "false", "off":
			return pyScalar{hash: "num:0"}, nil
		}
		ok = false
	case "int":
		var n *big.Int
		if n, ok = yamlInt(value); ok && n != nil {
			return pyScalar{hash: "num:" + n.String()}, nil
		}
	case "float":
		var f float64
		var shared bool
		if f, shared, ok = yamlFloat(value); ok {
			return c.float(f, shared), nil
		}
	case "binary":
		ok = base64Decodes(value)
	case "timestamp":
		ok = validTimestamp(value)
	default:
		return nil, fmt.Errorf("%w: could not determine a constructor for the tag %q", errFlow, n.tag)
	}
	if !ok {
		return nil, fmt.Errorf("%w: %q is not a valid %s", errFlow, value, n.tag)
	}
	return pyScalar{hash: n.tag + "\x00" + value}, nil
}

// float is a float's key identity: equal to an int of the same value (1.0 == 1), NaN equal only to itself; `.nan` is one shared
// object (SafeConstructor.nan_value), every other NaN a new one.
func (c *constructor) float(f float64, shared bool) pyScalar {
	switch {
	case math.IsNaN(f) && shared:
		return pyScalar{hash: "nan"}
	case math.IsNaN(f):
		c.unique++
		return pyScalar{hash: "nan:" + strconv.Itoa(c.unique)}
	case math.IsInf(f, 0):
		return pyScalar{hash: "num:" + strconv.FormatFloat(f, 'g', -1, 64)}
	case f == math.Trunc(f):
		n, _ := big.NewFloat(f).Int(nil)
		return pyScalar{hash: "num:" + n.String()}
	}
	return pyScalar{hash: "num:" + strconv.FormatFloat(f, 'g', -1, 64)}
}

// mapping is SafeConstructor.construct_mapping into dict: merge keys flattened first, then each pair (a container key is
// unhashable).
func (c *constructor) mapping(n *node, dict *pyDict) error {
	if n.kind != mappingNode {
		return fmt.Errorf("%w: expected a mapping node", errFlow)
	}
	if err := c.flatten(n, 0); err != nil {
		return err
	}
	for _, p := range n.pairs {
		key, err := c.object(p.key)
		if err != nil {
			return err
		}
		hash, hashable := hashOf(key)
		if !hashable {
			return fmt.Errorf("%w: found unhashable key", errFlow)
		}
		value, err := c.object(p.value)
		if err != nil {
			return err
		}
		dict.set(key, hash, value)
	}
	return nil
}

// pairs is construct_yaml_omap / construct_yaml_pairs: a sequence of one-pair mappings, each a (key, value) tuple.
func (c *constructor) pairs(n *node, list *pyList) error {
	if n.kind != sequenceNode {
		return fmt.Errorf("%w: expected a sequence", errFlow)
	}
	for _, sub := range n.items {
		if sub.kind != mappingNode || len(sub.pairs) != 1 {
			return fmt.Errorf("%w: expected a single mapping item", errFlow)
		}
		key, err := c.object(sub.pairs[0].key)
		if err != nil {
			return err
		}
		value, err := c.object(sub.pairs[0].value)
		if err != nil {
			return err
		}
		list.items = append(list.items, &pyList{items: []any{key, value}})
	}
	return nil
}

// flatten is SafeConstructor.flatten_mapping: a merge key's mapping (or each mapping of its sequence, the last first) goes
// before the node's own pairs, which win; a value key (=) becomes a str. It changes the node, as Python's does. The pairs it
// copies count against the document's maxMergedPairs, checked before they are copied.
func (c *constructor) flatten(n *node, depth int) error {
	if depth > maxFlowDepth {
		return fmt.Errorf("%w: merged too deep", errFlow)
	}
	var merge []pair
	for index := 0; index < len(n.pairs); {
		key, value := n.pairs[index].key, n.pairs[index].value
		switch key.tag {
		case tagMerge:
			n.pairs = append(n.pairs[:index:index], n.pairs[index+1:]...)
			switch value.kind {
			case mappingNode:
				if err := c.flatten(value, depth+1); err != nil {
					return err
				}
				if err := c.merging(len(value.pairs)); err != nil {
					return err
				}
				merge = append(merge, value.pairs...)
			case sequenceNode:
				sub := make([][]pair, 0, len(value.items))
				for _, item := range value.items {
					if item.kind != mappingNode {
						return fmt.Errorf("%w: expected a mapping for merging", errFlow)
					}
					if err := c.flatten(item, depth+1); err != nil {
						return err
					}
					if err := c.merging(len(item.pairs)); err != nil {
						return err
					}
					sub = append(sub, item.pairs)
				}
				for i := len(sub) - 1; i >= 0; i-- {
					merge = append(merge, sub[i]...)
				}
			case scalarNode:
				return fmt.Errorf("%w: expected a mapping or list of mappings for merging", errFlow)
			}
		case tagValue:
			key.tag = tagStr
			index++
		default:
			index++
		}
	}
	if len(merge) > 0 {
		n.pairs = append(merge, n.pairs...)
	}
	return nil
}

// merging counts PAIRS a merge is about to copy: errMerged past maxMergedPairs in the document.
func (c *constructor) merging(pairs int) error {
	c.merged += pairs
	if c.merged > maxMergedPairs {
		return errMerged
	}
	return nil
}

// ------------------------------------------------------------------------------------------------------------ scalar checks

// yamlInt is construct_yaml_int: the value (nil when a digit of another script leaves it unknown), and whether it takes the text.
func yamlInt(value string) (*big.Int, bool) {
	value = strings.ReplaceAll(value, "_", "")
	if value == "" {
		return nil, false
	}
	sign := int64(1)
	if value[0] == '-' {
		sign = -1
	}
	if value[0] == '-' || value[0] == '+' {
		value = value[1:]
	}
	var n *big.Int
	ok := true
	switch {
	case value == "0":
		n = big.NewInt(0)
	case strings.HasPrefix(value, "0b"):
		n, ok = pyInt(value[2:], 2)
	case strings.HasPrefix(value, "0x"):
		n, ok = pyInt(value[2:], 16)
	case value == "":
		return nil, false
	case value[0] == '0':
		n, ok = pyInt(value, 8)
	case strings.Contains(value, ":"):
		n = big.NewInt(0)
		for _, part := range strings.Split(value, ":") {
			digit, valid := pyInt(part, 10)
			if !valid {
				return nil, false
			}
			if n != nil && digit != nil {
				n.Add(n.Mul(n, big.NewInt(60)), digit)
			} else {
				n = nil
			}
		}
	default:
		n, ok = pyInt(value, 10)
	}
	if !ok || n == nil {
		return nil, ok
	}
	return n.Mul(n, big.NewInt(sign)), true
}

// pyInt is Python's int(text, base) (no underscores: the caller removed them): its value (nil when a digit of another script
// leaves it unknown), and whether int takes the text.
func pyInt(text string, base int) (*big.Int, bool) {
	text = strings.TrimFunc(text, unicode.IsSpace)
	negative := false
	if text != "" && (text[0] == '-' || text[0] == '+') {
		negative = text[0] == '-'
		text = text[1:]
	}
	if len(text) >= 2 && text[0] == '0' {
		prefix := map[int]byte{2: 'b', 8: 'o', 16: 'x'}[base]
		if prefix != 0 && (text[1] == prefix || text[1] == prefix-'a'+'A') {
			text = text[2:]
		}
	}
	if text == "" {
		return nil, false
	}
	known := true
	for _, r := range text {
		digit := -1
		switch {
		case r >= '0' && r <= '9':
			digit = int(r - '0')
		case r >= 'a' && r <= 'z':
			digit = int(r-'a') + 10
		case r >= 'A' && r <= 'Z':
			digit = int(r-'A') + 10
		case unicode.IsDigit(r) && base >= 10: // a decimal digit of another script: int reads it, its value is not worked out here
			digit, known = 0, false
		}
		if digit < 0 || digit >= base {
			return nil, false
		}
	}
	if !known {
		return nil, true
	}
	n, ok := new(big.Int).SetString(text, base)
	if !ok {
		return nil, true
	}
	if negative {
		n.Neg(n)
	}
	return n, true
}

// pyFloatText is the text Python's float() takes, once stripped.
var pyFloatText = lazyre.New(`^[-+]?(?:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|inf|infinity|nan)$`) //nolint:gochecknoglobals // a compiled constant

// yamlFloat is construct_yaml_float: the value, whether it is the one shared NaN (`.nan`), and whether it takes the text.
func yamlFloat(value string) (f float64, shared, ok bool) {
	value = strings.ToLower(strings.ReplaceAll(value, "_", ""))
	if value == "" {
		return 0, false, false
	}
	sign := 1.0
	if value[0] == '-' {
		sign = -1
	}
	if value[0] == '-' || value[0] == '+' {
		value = value[1:]
	}
	switch {
	case value == ".inf":
		return sign * math.Inf(1), false, true
	case value == ".nan":
		return math.NaN(), true, true
	case strings.Contains(value, ":"):
		parts := strings.Split(value, ":")
		base := 1.0
		for i := len(parts) - 1; i >= 0; i-- {
			digit, valid := pyFloat(parts[i])
			if !valid {
				return 0, false, false
			}
			f += digit * base
			base *= 60
		}
		return sign * f, false, true
	}
	f, ok = pyFloat(value)
	return sign * f, false, ok
}

// pyFloat is Python's float(text).
func pyFloat(text string) (float64, bool) {
	text = strings.TrimFunc(text, unicode.IsSpace)
	if !pyFloatText.MatchString(strings.ToLower(text)) {
		return 0, false
	}
	f, err := strconv.ParseFloat(text, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) { // a value past the range is inf, as Python's
		return 0, false
	}
	return f, true
}

// base64Decodes is whether base64.decodebytes takes value: ASCII only, then binascii.a2b_base64 (not strict: characters outside
// the alphabet are skipped, padding ends the data once it completes a quad).
func base64Decodes(value string) bool {
	const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
	quad, pads := 0, 0
	for i := 0; i < len(value); i++ {
		ch := value[i]
		if ch >= 0x80 {
			return false
		}
		if ch == '=' {
			if quad >= 2 { // C's `quad_pos >= 2 && quad_pos + ++pads >= 4`: a pad counts only after two characters
				pads++
				if quad+pads >= 4 {
					return true
				}
			}
			continue
		}
		if strings.IndexByte(alphabet, ch) < 0 {
			continue
		}
		pads = 0
		quad = (quad + 1) % 4
	}
	return quad == 0
}

// timestampText is SafeConstructor.timestamp_regexp.
var timestampText = lazyre.New(`^([0-9][0-9][0-9][0-9])-([0-9][0-9]?)-([0-9][0-9]?)` + //nolint:gochecknoglobals // a compiled constant
	`(?:(?:[Tt]|[ \t]+)([0-9][0-9]?):([0-9][0-9]):([0-9][0-9])(?:\.([0-9]*))?` +
	`(?:[ \t]*(Z|([-+])([0-9][0-9]?)(?::([0-9][0-9]))?))?)?\n?$`)

// validTimestamp is whether construct_yaml_timestamp makes a date or datetime of value (datetime refuses a day the month does
// not have, an hour past 23, a second past 59 and an offset of a day or more).
func validTimestamp(value string) bool {
	m := timestampText.FindStringSubmatch(value)
	if m == nil {
		return false
	}
	num := func(s string) int {
		n, _ := strconv.Atoi(s)
		return n
	}
	year, month, day := num(m[1]), num(m[2]), num(m[3])
	if year < 1 || month < 1 || month > 12 || day < 1 || day > daysIn(year, month) {
		return false
	}
	if m[4] == "" {
		return true
	}
	if num(m[4]) > 23 || num(m[5]) > 59 || num(m[6]) > 59 {
		return false
	}
	return m[9] == "" || num(m[10])*60+num(m[11]) < 24*60
}

func daysIn(year, month int) int {
	switch month {
	case 2:
		if year%4 == 0 && (year%100 != 0 || year%400 == 0) {
			return 29
		}
		return 28
	case 4, 6, 9, 11:
		return 30
	}
	return 31
}

// defaultTag is a collection's tag: its own, or the default for its kind when it has none or `!`.
func defaultTag(tag, fallback string) string {
	if tag == "" || tag == "!" {
		return fallback
	}
	return tag
}
