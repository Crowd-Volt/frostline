// Package typing judges what `type` put into a field: which text input changed between two reads of the screen, whether it
// holds the typed text, what a retype may delete, and, for a field whose app writes its value back, when the next key may go
// out. It is a pure port of the Python `type` check (frostline_core and frostline_type_ack). Its one promise: nothing is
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

// Field names a text input between two reads: the app's node index, or a hosted process and the node's index in its own tree.
type Field struct {
	PID    int
	Index  int
	Hosted bool
}

// Value is what a field holds in one read. A secure field's text is its bullets; Hash is the observer's keyed hash of its
// text, when the read asked for one; Web marks a web view's DOM field.
type Value struct {
	Text string
	Hash string
	Web  bool
}

// Values are the fields that have a value, in the tree's order.
type Values struct {
	byField map[Field]Value
	order   []Field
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
	Empty bool   `json:"empty"`
	Web   bool   `json:"web"`
}

func keyOf(node *observe.Node) Field {
	if node.Synthetic == "hosted" && node.PID != 0 {
		index := int(node.ID)
		if node.HostedIndex != nil {
			index = *node.HostedIndex
		}
		return Field{Hosted: true, PID: int(node.PID), Index: index}
	}
	return Field{Index: int(node.ID)}
}

// ValuesOf is the value of every node that has one. A known empty input reads "" (a native one's value is then its
// placeholder); a field absent from the result is one this read did not see.
func ValuesOf(nodes []observe.Node) *Values {
	out := NewValues()
	for i := range nodes {
		node := &nodes[i]
		var extra nodeExtra
		if len(node.Raw) != 0 {
			_ = json.Unmarshal(node.Raw, &extra) // a node whose extras do not read has none
		}
		web := extra.Web || node.Class == "WKWebElement"
		empty := extra.Empty || web && node.Field && node.Value == ""
		if !empty && node.Value == "" {
			continue
		}
		value := Value{Text: node.Value, Hash: extra.VH, Web: web}
		if empty {
			value.Text = ""
		}
		out.Set(keyOf(node), value)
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

// IsSecure reports whether a value is a secure field's: bullets and nothing else.
func IsSecure(value string) bool {
	return value != "" && strings.Trim(value, string(Bullet)) == ""
}
