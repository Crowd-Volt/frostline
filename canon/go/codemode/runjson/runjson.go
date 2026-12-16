// Package runjson holds the JSON values a Code Mode run passes between the guest, the broker and the verbs: decoded objects
// (map[string]jsonValue) whose numbers stay json.Number, so an integer and a float are told apart as Python's json module tells them
// apart, and encoded compact with no HTML escaping, as json.dumps(..., ensure_ascii=False, separators=(',', ':')) writes them.
package runjson

import (
	"bytes"
	"encoding/json"
	"math"
	"strconv"
	"strings"
)

// jsonValue is a decoded JSON value (nil, bool, json.Number, string, []any, map[string]any).
type jsonValue = any

// Object is one decoded JSON object.
type Object = map[string]jsonValue

// Decode reads one JSON value with its numbers kept as json.Number.
func Decode(data []byte) (jsonValue, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var v jsonValue
	if err := decoder.Decode(&v); err != nil {
		return nil, err
	}
	return v, nil
}

// DecodeObject reads one JSON object; ok is false when data is not one.
func DecodeObject(data []byte) (Object, bool) {
	v, err := Decode(data)
	if err != nil {
		return nil, false
	}
	o, ok := v.(Object)
	return o, ok
}

// Encode writes v compact, with no HTML escaping (json.dumps with ensure_ascii=False).
func Encode(v jsonValue) []byte {
	var out bytes.Buffer
	encoder := json.NewEncoder(&out)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(v); err != nil {
		return []byte("null")
	}
	return bytes.TrimSuffix(out.Bytes(), []byte("\n"))
}

// Size is the byte length of v encoded (frostline_run.result_size).
func Size(v jsonValue) int { return len(Encode(v)) }

// Int is v as Python's `type(v) is int`: a JSON number with no fraction or exponent, or a Go integer.
func Int(v jsonValue) (int64, bool) {
	switch n := v.(type) {
	case json.Number:
		if strings.ContainsAny(string(n), ".eE") {
			return 0, false
		}
		i, err := strconv.ParseInt(string(n), 10, 64)
		return i, err == nil
	case int:
		return int64(n), true
	case int64:
		return n, true
	}
	return 0, false
}

// Number is v as a Python int or float (never a bool): its value, and false for anything else or a non-finite one.
func Number(v jsonValue) (float64, bool) {
	switch n := v.(type) {
	case json.Number:
		f, err := strconv.ParseFloat(string(n), 64)
		return f, err == nil && !math.IsInf(f, 0) && !math.IsNaN(f)
	case int:
		return float64(n), true
	case int64:
		return float64(n), true
	case float64:
		return n, !math.IsInf(n, 0) && !math.IsNaN(n)
	}
	return 0, false
}

// String is v when it is a string.
func String(v jsonValue) (string, bool) {
	s, ok := v.(string)
	return s, ok
}

// Text is v when it is a string, else "".
func Text(v jsonValue) string {
	s, _ := v.(string)
	return s
}

// Obj is v when it is an object.
func Obj(v jsonValue) (Object, bool) {
	o, ok := v.(Object)
	return o, ok
}

// List is v when it is a list.
func List(v jsonValue) ([]jsonValue, bool) {
	l, ok := v.([]jsonValue)
	return l, ok
}

// IsTrue is Python's `v is True`.
func IsTrue(v jsonValue) bool {
	b, ok := v.(bool)
	return ok && b
}

// IsFalse is Python's `v is False`.
func IsFalse(v jsonValue) bool {
	b, ok := v.(bool)
	return ok && !b
}

// Truthy is Python truthiness of a decoded JSON value.
func Truthy(v jsonValue) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case json.Number:
		f, err := strconv.ParseFloat(string(x), 64)
		return err != nil || f != 0
	case int:
		return x != 0
	case int64:
		return x != 0
	case float64:
		return x != 0
	case []jsonValue:
		return len(x) > 0
	case Object:
		return len(x) > 0
	}
	return true
}

// Clone is a deep copy of a decoded JSON value (json.loads(json.dumps(v))).
func Clone(v jsonValue) jsonValue {
	switch x := v.(type) {
	case Object:
		out := make(Object, len(x))
		for k, item := range x {
			out[k] = Clone(item)
		}
		return out
	case []jsonValue:
		out := make([]jsonValue, len(x))
		for i, item := range x {
			out[i] = Clone(item)
		}
		return out
	}
	return v
}

// Float is f as a JSON number printed as Python prints a float (1.0, 0.5).
func Float(f float64) json.Number {
	text := strconv.FormatFloat(f, 'g', -1, 64)
	if !strings.ContainsAny(text, ".eEn") {
		text += ".0"
	}
	return json.Number(text)
}

// Round1 is round(f, 1) as a JSON number (Python prints 12.0, not 12).
func Round1(f float64) json.Number { return Float(math.Round(f*10) / 10) }

// G is Python's '%g' of f.
func G(f float64) string { return strconv.FormatFloat(f, 'g', 6, 64) }
