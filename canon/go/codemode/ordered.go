package codemode

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"slices"
	"strconv"
	"strings"
)

// valueKind is the JSON type of a decoded value.
type valueKind int

const (
	kindNull valueKind = iota
	kindBool
	kindNumber
	kindString
	kindArray
	kindObject
)

// member is one key of an object, in source order.
type member struct {
	value *value
	key   string
}

// value is a JSON value that keeps object keys in source order, as Python's json module does.
// The Code Mode surface renders declarations and descriptions from it byte for byte.
type value struct {
	str     string // the string, or the number's source literal
	items   []*value
	members []member
	kind    valueKind
	boolean bool
}

var errTrailingData = errors.New("trailing data after the JSON value")

// duplicates says what a repeated object key does.
type duplicates int

const (
	refuseDuplicates  duplicates = iota // the generated contract: a repeated key is an error
	lastDuplicateWins                   // caller JSON, read as Python's json.loads does: the last value, at the first position
)

func decodeOrdered(data []byte) (*value, error) { return decodeWith(data, refuseDuplicates) }

func decodeWith(data []byte, policy duplicates) (*value, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	result, err := decodeValue(decoder, policy)
	if err != nil {
		return nil, err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errTrailingData
	}
	return result, nil
}

func decodeValue(decoder *json.Decoder, policy duplicates) (*value, error) {
	token, err := decoder.Token()
	if err != nil {
		return nil, fmt.Errorf("decode code mode contract: %w", err)
	}
	switch typed := token.(type) {
	case nil:
		return &value{kind: kindNull}, nil
	case bool:
		return &value{kind: kindBool, boolean: typed}, nil
	case json.Number:
		return &value{kind: kindNumber, str: typed.String()}, nil
	case string:
		return &value{kind: kindString, str: typed}, nil
	case json.Delim:
		return decodeContainer(decoder, typed, policy)
	default:
		return nil, fmt.Errorf("decode code mode contract: unexpected token %v", token)
	}
}

func decodeContainer(decoder *json.Decoder, delim json.Delim, policy duplicates) (*value, error) {
	if delim == '[' {
		result := &value{kind: kindArray}
		for decoder.More() {
			item, err := decodeValue(decoder, policy)
			if err != nil {
				return nil, err
			}
			result.items = append(result.items, item)
		}
		_, err := decoder.Token()
		return result, wrapDecode(err)
	}
	result := &value{kind: kindObject}
	for decoder.More() {
		token, err := decoder.Token()
		if err != nil {
			return nil, wrapDecode(err)
		}
		key, ok := token.(string)
		if !ok {
			return nil, fmt.Errorf("decode code mode contract: object key %v", token)
		}
		duplicate := result.has(key)
		if duplicate && policy == refuseDuplicates {
			return nil, fmt.Errorf("decode code mode contract: duplicate key %q", key)
		}
		item, err := decodeValue(decoder, policy)
		if err != nil {
			return nil, err
		}
		if duplicate {
			for i := range result.members {
				if result.members[i].key == key {
					result.members[i].value = item
				}
			}
			continue
		}
		result.members = append(result.members, member{key: key, value: item})
	}
	_, err := decoder.Token()
	return result, wrapDecode(err)
}

func wrapDecode(err error) error {
	if err != nil {
		return fmt.Errorf("decode code mode contract: %w", err)
	}
	return nil
}

// lookup returns the member named key and whether it exists; an absent member is a JSON null.
func (v *value) lookup(key string) (*value, bool) {
	if v != nil && v.kind == kindObject {
		for _, m := range v.members {
			if m.key == key && m.value != nil {
				return m.value, true
			}
		}
	}
	return &value{kind: kindNull}, false
}

// get returns the member named key, or a JSON null when it is absent.
func (v *value) get(key string) *value {
	if found, ok := v.lookup(key); ok && found != nil {
		return found
	}
	return &value{kind: kindNull}
}

// has reports whether the object has a member named key.
func (v *value) has(key string) bool {
	_, found := v.lookup(key)
	return found
}

// text returns the member named key when it is a string.
func (v *value) text(key string) string {
	if found := v.get(key); found.kind == kindString {
		return found.str
	}
	return ""
}

// strings returns the string items of the member named key.
func (v *value) strings(key string) []string {
	found := v.get(key)
	result := make([]string, 0, len(found.items))
	for _, item := range found.items {
		if item.kind == kindString {
			result = append(result, item.str)
		}
	}
	return result
}

// JSONStyle selects json.dumps options: separators (",", ":") when Compact, ensure_ascii when ASCII, sort_keys.
type JSONStyle struct {
	Compact  bool
	ASCII    bool
	SortKeys bool
}

// pythonJSON renders v as Python's json.dumps does with the default separators.
func (v *value) pythonJSON(asciiOnly bool) string {
	return v.render(JSONStyle{ASCII: asciiOnly})
}

// pythonCompact renders v as json.dumps(..., separators=(",", ":")) does.
func (v *value) pythonCompact(asciiOnly bool) string {
	return v.render(JSONStyle{Compact: true, ASCII: asciiOnly})
}

func (v *value) render(style JSONStyle) string {
	var out strings.Builder
	v.writePython(&out, style)
	return out.String()
}

func (v *value) writePython(out *strings.Builder, style JSONStyle) {
	itemSep, keySep := ", ", ": "
	if style.Compact {
		itemSep, keySep = ",", ":"
	}
	switch v.kind {
	case kindNull:
		out.WriteString("null")
	case kindBool:
		out.WriteString(strconv.FormatBool(v.boolean))
	case kindNumber:
		out.WriteString(pythonNumber(v.str))
	case kindString:
		out.WriteString(pythonString(v.str, style.ASCII))
	case kindArray:
		out.WriteByte('[')
		for i, item := range v.items {
			if i > 0 {
				out.WriteString(itemSep)
			}
			item.writePython(out, style)
		}
		out.WriteByte(']')
	case kindObject:
		members := v.members
		if style.SortKeys {
			members = slices.Clone(members)
			slices.SortStableFunc(members, func(a, b member) int { return strings.Compare(a.key, b.key) })
		}
		out.WriteByte('{')
		for i, m := range members {
			if i > 0 {
				out.WriteString(itemSep)
			}
			out.WriteString(pythonString(m.key, style.ASCII))
			out.WriteString(keySep)
			m.value.writePython(out, style)
		}
		out.WriteByte('}')
	}
}

// pythonNumber renders a JSON number literal as Python prints the int or float json.loads makes of it.
func pythonNumber(literal string) string {
	if !strings.ContainsAny(literal, ".eE") {
		return literal
	}
	number, err := strconv.ParseFloat(literal, 64)
	if err != nil || math.IsInf(number, 0) {
		return literal
	}
	scientific := strconv.FormatFloat(number, 'e', -1, 64)
	mark := strings.IndexByte(scientific, 'e')
	exponent, _ := strconv.Atoi(scientific[mark+1:])
	if exponent < -4 || exponent >= 16 {
		return scientific
	}
	fixed := strconv.FormatFloat(number, 'f', -1, 64)
	if !strings.Contains(fixed, ".") {
		fixed += ".0"
	}
	return fixed
}

// pythonString quotes s as Python's json module does (ensure_ascii decides whether non-ASCII is escaped).
func pythonString(s string, asciiOnly bool) string {
	var out strings.Builder
	out.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			out.WriteString(`\"`)
		case '\\':
			out.WriteString(`\\`)
		case '\n':
			out.WriteString(`\n`)
		case '\r':
			out.WriteString(`\r`)
		case '\t':
			out.WriteString(`\t`)
		case '\b':
			out.WriteString(`\b`)
		case '\f':
			out.WriteString(`\f`)
		default:
			switch {
			case r < 0x20 || (asciiOnly && r >= 0x7f && r < 0x10000):
				fmt.Fprintf(&out, `\u%04x`, r)
			case asciiOnly && r >= 0x10000:
				r -= 0x10000
				fmt.Fprintf(&out, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
			default:
				out.WriteRune(r)
			}
		}
	}
	out.WriteByte('"')
	return out.String()
}

// pythonStrings renders a list of strings as json.dumps does.
func pythonStrings(items []string) string {
	list := &value{kind: kindArray}
	for _, item := range items {
		list.items = append(list.items, &value{kind: kindString, str: item})
	}
	return list.pythonJSON(true)
}
