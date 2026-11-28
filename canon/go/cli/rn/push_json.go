package rn

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// This file is Python's json module for what `rn push` hashes: json.dumps(sort_keys=True, ensure_ascii=True) and json.loads.
// A cached shell is found by a hash of that text, so every byte has to match.

// pushPyJSON is json.dumps(v, sort_keys=True), compact with separators=(',', ':'), otherwise with Python's default ', ' and ': '.
func pushPyJSON(v any, compact bool) (string, error) {
	enc := pushJSONEncoder{item: ", ", key: ": "}
	if compact {
		enc.item, enc.key = ",", ":"
	}
	if err := enc.value(v); err != nil {
		return "", err
	}
	return enc.b.String(), nil
}

// pushPyQuote is json.dumps of one str.
func pushPyQuote(s string) string {
	var b strings.Builder
	pushQuoteJSON(&b, s)
	return b.String()
}

type pushJSONEncoder struct {
	item, key string
	b         strings.Builder
}

func (e *pushJSONEncoder) value(v any) error {
	switch v := v.(type) {
	case nil:
		e.b.WriteString("null")
	case bool:
		e.b.WriteString(strconv.FormatBool(v))
	case string:
		pushQuoteJSON(&e.b, v)
	case int:
		e.b.WriteString(strconv.Itoa(v))
	case int64:
		e.b.WriteString(strconv.FormatInt(v, 10))
	case float64:
		e.b.WriteString(pushPyFloat(v))
	case json.Number:
		return e.number(v)
	case []string:
		items := make([]any, len(v))
		for i, s := range v {
			items[i] = s
		}
		return e.array(items)
	case []any:
		return e.array(v)
	case map[string]any:
		return e.object(v)
	default:
		return pushValueErr("Object of type %T is not JSON serializable", v)
	}
	return nil
}

func (e *pushJSONEncoder) number(n json.Number) error {
	text := n.String()
	if !strings.ContainsAny(text, ".eE") {
		if text == "-0" {
			text = "0"
		}
		e.b.WriteString(text)
		return nil
	}
	f, err := strconv.ParseFloat(text, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) {
		return pushValueErr("invalid number %s", text)
	}
	e.b.WriteString(pushPyFloat(f))
	return nil
}

func (e *pushJSONEncoder) array(items []any) error {
	e.b.WriteByte('[')
	for i, item := range items {
		if i > 0 {
			e.b.WriteString(e.item)
		}
		if err := e.value(item); err != nil {
			return err
		}
	}
	e.b.WriteByte(']')
	return nil
}

func (e *pushJSONEncoder) object(m map[string]any) error {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys) // UTF-8 byte order is code point order, which is Python's str order
	e.b.WriteByte('{')
	for i, k := range keys {
		if i > 0 {
			e.b.WriteString(e.item)
		}
		pushQuoteJSON(&e.b, k)
		e.b.WriteString(e.key)
		if err := e.value(m[k]); err != nil {
			return err
		}
	}
	e.b.WriteByte('}')
	return nil
}

// pushQuoteJSON writes s as Python's ensure_ascii does: everything outside space..~ is \uXXXX, astral characters as a pair.
func pushQuoteJSON(b *strings.Builder, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r >= ' ' && r <= '~':
			b.WriteRune(r)
		case r > 0xffff:
			r -= 0x10000
			fmt.Fprintf(b, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
		default:
			fmt.Fprintf(b, `\u%04x`, r)
		}
	}
	b.WriteByte('"')
}

// pushPyFloat is repr(float): the shortest digits that round-trip, in Python's fixed or exponent layout.
func pushPyFloat(f float64) string {
	switch {
	case math.IsNaN(f):
		return "NaN"
	case math.IsInf(f, 1):
		return "Infinity"
	case math.IsInf(f, -1):
		return "-Infinity"
	}
	sign := ""
	if math.Signbit(f) {
		sign = "-"
	}
	text := strconv.FormatFloat(math.Abs(f), 'e', -1, 64)
	mantissa, exponent, _ := strings.Cut(text, "e")
	digits := strings.Replace(mantissa, ".", "", 1)
	exp10, _ := strconv.Atoi(exponent)
	point := exp10 + 1 // the decimal point sits after this many digits
	switch {
	case point <= -4 || point > 16:
		out := digits[:1]
		if len(digits) > 1 {
			out += "." + digits[1:]
		}
		e := point - 1
		esign := "+"
		if e < 0 {
			esign, e = "-", -e
		}
		return fmt.Sprintf("%s%se%s%02d", sign, out, esign, e)
	case point <= 0:
		return sign + "0." + strings.Repeat("0", -point) + digits
	case point >= len(digits):
		return sign + digits + strings.Repeat("0", point-len(digits)) + ".0"
	default:
		return sign + digits[:point] + "." + digits[point:]
	}
}

// pushParseJSON is json.loads(path.read_text()): numbers keep their text, text must be UTF-8 and hold exactly one value.
func pushParseJSON(data []byte) (any, error) {
	if !utf8.Valid(data) {
		return nil, pushValueErr("'utf-8' codec can't decode the file: invalid UTF-8")
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, &pushPyError{msg: err.Error(), err: err}
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return nil, pushValueErr("Extra data after the JSON value")
	}
	return v, nil
}

// pushPyTruthy is bool(value) for what a JSON file or a plist can hold.
func pushPyTruthy(v any) bool {
	switch v := v.(type) {
	case nil:
		return false
	case bool:
		return v
	case string:
		return v != ""
	case int64:
		return v != 0
	case float64:
		return v != 0
	case json.Number:
		f, _ := strconv.ParseFloat(v.String(), 64)
		return f != 0
	case []any:
		return len(v) > 0
	case map[string]any:
		return len(v) > 0
	case []byte:
		return len(v) > 0
	default:
		return true
	}
}
