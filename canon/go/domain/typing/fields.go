// Package typing judges what `type` put into a field: which text input changed between two reads of the screen, whether it
// holds the typed text, what a retype may delete, and, for a field whose app writes its value back, when the next key may go
// out. It began as a port of the Python `type` check (frostline_core and frostline_type_ack). Its one promise: nothing is
// deleted unless this `type` is proved to have put it there (11-28: a caret inside the text read as doubled keys, and the
// retype erased what the user had).
//
// Lengths and positions are in characters (code points), as Python's are.
package typing

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"slices"
	"strings"

	"frostline/domain/observe"
)

// Field names a text input between two reads. A native text input is named by its view (View: the observer's number for it,
// never reused in the app's process), else, from an observer that gives none, by its place among the read's native text inputs
// and the classes of all of them in order (Input, Layout); another node with a value by the app's node index; a hosted
// process's node by the process and its index in its own tree. A node index moves when the app adds views before the field
// (MEASURED: Wikipedia's search field went from node 133 to 278 once its results showed), so a native text input is never
// named by it, and a place is not proof of which input it is: nothing is deleted from an input named by its place.
type Field struct {
	Layout string
	PID    int
	Index  int
	View   int64
	Hosted bool
	Input  bool
}

// Value is what a field holds in one read. A secure field's text is its bullets; Hash is the observer's keyed hash of its
// text, when the read asked for one; Web marks a web view's DOM field.
type Value struct {
	Text string
	Hash string
	Web  bool
	// Whole says that Text was read from the field itself, not out of the tree, which carries only the beginning of a long one.
	Whole bool
}

// Values are the fields that have a value, in the tree's order, and the native text inputs the observer marked focused.
type Values struct {
	byField map[Field]Value
	order   []Field
	focused []Field
}

// Focused is the one native text input this read saw focused, named by its view; false when none, more than one (two windows),
// or one without a view number.
func (v *Values) Focused() (Field, bool) {
	if v == nil || len(v.focused) != 1 || v.focused[0].View == 0 {
		return Field{}, false
	}
	return v.focused[0], true
}

// HasFocus reports whether this read saw field, and only it, focused.
func (v *Values) HasFocus(field Field) bool {
	focused, ok := v.Focused()
	return ok && focused == field
}

// NewValues is an empty read.
func NewValues() *Values { return &Values{byField: map[Field]Value{}} }

// Set keeps field's value; a field read twice keeps its first place and its last value.
func (v *Values) Set(field Field, value Value) {
	if _, seen := v.byField[field]; !seen {
		v.order = append(v.order, field)
	}
	v.byField[field] = value
}

// Get is field's value, and whether the read saw it. A read that failed (nil) saw nothing.
func (v *Values) Get(field Field) (Value, bool) {
	if v == nil {
		return Value{}, false
	}
	value, ok := v.byField[field]
	return value, ok
}

// Text is field's text, empty for a field the read did not see.
func (v *Values) Text(field Field) string { return v.byField[field].Text }

// Fields are the fields in the tree's order.
func (v *Values) Fields() []Field { return v.order }

// HasHosted reports whether any field is a hosted process's.
func (v *Values) HasHosted() bool {
	return slices.ContainsFunc(v.order, func(f Field) bool { return f.Hosted })
}

// HasAsync reports whether any field is a hosted process's or a web view's DOM field, whose keys land after the injector.
func (v *Values) HasAsync() bool {
	return v != nil && slices.ContainsFunc(v.order, func(f Field) bool { return f.Hosted || v.byField[f].Web })
}

// Equal reports whether two reads saw the same fields holding the same texts.
func (v *Values) Equal(other *Values) bool {
	if v == nil || other == nil || len(v.byField) != len(other.byField) {
		return false
	}
	for field, value := range v.byField {
		if held, ok := other.byField[field]; !ok || held.Text != value.Text {
			return false
		}
	}
	return true
}

// Only is the read with just field in it, empty when the read did not see it.
func (v *Values) Only(field Field) *Values {
	out := NewValues()
	if value, ok := v.byField[field]; ok {
		out.Set(field, value)
	}
	return out
}

// nodeExtra is what a node says about its value beyond what observe.Node holds.
type nodeExtra struct {
	VH    string `json:"vh"`
	FID   int64  `json:"fid"`
	Empty bool   `json:"empty"`
	Web   bool   `json:"web"`
	Focus bool   `json:"focus"`
}

// keyOf names a node; inputs is the number of native text inputs before it in the read.
func keyOf(node *observe.Node, extra nodeExtra, web bool, inputs int, layout string) Field {
	switch {
	case node.Synthetic == "hosted" && node.PID != 0:
		index := int(node.ID)
		if node.HostedIndex != nil {
			index = *node.HostedIndex
		}
		return Field{Hosted: true, PID: int(node.PID), Index: index}
	case nativeInput(node, web) && extra.FID > 0:
		return Field{Input: true, View: extra.FID}
	case nativeInput(node, web):
		return Field{Index: inputs, Input: true, Layout: layout}
	}
	return Field{Index: int(node.ID)}
}

func webNode(node *observe.Node, extra nodeExtra) bool {
	return extra.Web || node.Class == "WKWebElement"
}

// nativeInput: the observer marks the app's own text inputs (a UITextField or a UITextView) "field".
func nativeInput(node *observe.Node, web bool) bool {
	return node.Field && !web && node.Synthetic == ""
}

// ValuesOf is the value of every node that has one. A known empty input reads "" (a native one's value is then its
// placeholder); a field absent from the result is one this read did not see.
func ValuesOf(nodes []observe.Node) *Values {
	out := NewValues()
	extras := make([]nodeExtra, len(nodes))
	var classes []string
	for i := range nodes {
		if len(nodes[i].Raw) != 0 {
			_ = json.Unmarshal(nodes[i].Raw, &extras[i]) // a node whose extras do not read has none
		}
		if nativeInput(&nodes[i], webNode(&nodes[i], extras[i])) {
			classes = append(classes, nodes[i].Class)
		}
	}
	layout := strings.Join(classes, "\x00")
	inputs := 0
	for i := range nodes {
		node, extra := &nodes[i], extras[i]
		web := webNode(node, extra)
		key := keyOf(node, extra, web, inputs, layout)
		if key.Input {
			inputs++ // counted whether or not it has a value: an input's place does not depend on what it holds
			if extra.Focus {
				out.focused = append(out.focused, key)
			}
		}
		empty := extra.Empty || web && node.Field && node.Value == ""
		if !empty && node.Value == "" {
			continue
		}
		value := Value{Text: node.Value, Hash: extra.VH, Web: web}
		if empty {
			value.Text = ""
		}
		out.Set(key, value)
	}
	return out
}

// ValueHash is the observer's keyed hash of a secure field's text: the first 8 bytes of HMAC-SHA256(key, text), in hex.
func ValueHash(key, text string) string {
	mac := hmac.New(sha256.New, []byte(key))
	_, _ = mac.Write([]byte(text))
	return hex.EncodeToString(mac.Sum(nil))[:16]
}

// Bullet is what a secure field shows for each character.
const Bullet = '•'

// The most the observer's tree carries of one value: characters in UTF-16 units, and bullets.
const (
	treeText    = 240
	treeBullets = 32
)

// Cut reports whether the value may be only the beginning of what its field holds.
func (v Value) Cut() bool {
	if v.Whole {
		return false
	}
	if IsSecure(v.Text) {
		return runes(v.Text) == treeBullets
	}
	n := UTF16Len(v.Text)
	return n == treeText || n == treeText-1 // one less where a pair would be torn
}

// IsSecure reports whether a value is a secure field's: bullets and nothing else.
func IsSecure(value string) bool {
	return value != "" && strings.Trim(value, string(Bullet)) == ""
}
