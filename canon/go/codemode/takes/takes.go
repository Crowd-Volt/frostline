// Package takes holds what a Code Mode run's d.record needs of a take (frostline_region_record.py): the target and expected-end
// words of a region take, its contact strip (the frames on the app clock at even steps, one picture), and `frostline record
// analyze` of its layer export, asked of the kit's front.
package takes

import (
	"encoding/json"
	"math"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/codemode/runjson"
)

// FrontPath is where a kit installs its front, below the kit folder: `frostline record analyze` is the one motion analysis.
const FrontPath = "libexec/frostline-client/frostline-linux-arm64"

// Front is the kit's front (frostline_region_record.FRONT) in the kit folder kit.
func Front(kit string) string { return filepath.Join(kit, FrontPath) }

// RegionError is a refused or failed region take (frostline_region_record.RegionError): Code is the reply's error, Message its text.
type RegionError struct {
	Code    string
	Message string
}

func (e *RegionError) Error() string { return e.Message }

func refuse(code, message string) *RegionError { return &RegionError{Code: code, Message: message} }

// Rect is a point rectangle x, y, w, h: each value as the caller gave it (an integer stays one) or, from text, a float.
type Rect [4]json.Number

// Values are the rectangle's numbers.
func (r Rect) Values() [4]float64 {
	var out [4]float64
	for i, v := range r {
		out[i], _ = strconv.ParseFloat(string(v), 64)
	}
	return out
}

// String is the rectangle as `--rect=` takes it: Python's str of each value, joined with commas.
func (r Rect) String() string {
	parts := make([]string, len(r))
	for i, v := range r {
		parts[i] = string(v)
	}
	return strings.Join(parts, ",")
}

// PointRect is frostline_region_record.point_rect of options[key] (d.record's expectedEnd): an object of exactly x, y, w and h, or
// the text "x,y,w,h", each value a finite number of at most 8192 points either way, the size positive.
func PointRect(options runjson.Object, key string) (Rect, error) { return pointRect(options[key]) }

func pointRect(value any) (Rect, error) {
	bad := refuse("usage", "rectangle uses finite x, y, w and h in points with a positive size")
	var rect Rect
	var values [4]float64
	switch v := value.(type) {
	case runjson.Object:
		if len(v) != 4 {
			return rect, bad
		}
		for i, key := range [4]string{"x", "y", "w", "h"} {
			item, has := v[key]
			if !has {
				return rect, bad
			}
			text, f, ok := pyNumber(item)
			if !ok {
				return rect, bad
			}
			rect[i], values[i] = text, f
		}
	case string:
		parts := strings.Split(v, ",")
		if len(parts) != 4 {
			return rect, bad
		}
		for i, part := range parts {
			f, ok := pyFloat(part)
			if !ok {
				return rect, bad
			}
			rect[i], values[i] = json.Number(pyRepr(f)), f
		}
	default:
		return rect, bad
	}
	for i, f := range values {
		if math.IsNaN(f) || f < -8192 || f > 8192 || (i >= 2 && f <= 0) {
			return rect, bad
		}
	}
	return rect, nil
}

// TargetArgs is frostline_region_record.target_args of options[key] (d.record's target): the recorder's words for a take's
// target, a label or identifier (--element=, also as {label} or {id}) or a point rectangle (--rect=, also as {rect}).
func TargetArgs(options runjson.Object, key string) ([]string, error) {
	return targetArgs(options[key])
}

func targetArgs(value any) ([]string, error) {
	if outer, isObject := value.(runjson.Object); isObject {
		if rect, wrapped := outer["rect"]; wrapped && len(outer) == 1 {
			value = rect
		}
		inner, named := value.(runjson.Object)
		if !named || len(inner) != 1 || (!has(inner, "label") && !has(inner, "id")) {
			rect, err := pointRect(value)
			if err != nil {
				return nil, err
			}
			return []string{"--rect=" + rect.String()}, nil
		}
		for _, only := range inner {
			value = only
		}
	}
	if text, isText := value.(string); isText && text != "" && utf8.RuneCountInString(text) <= 240 && printable(text) {
		return []string{"--element=" + text}, nil
	}
	return nil, refuse("usage", "target is a label, identifier or point rectangle")
}

func has(o runjson.Object, key string) bool {
	_, ok := o[key]
	return ok
}

func printable(text string) bool {
	for _, r := range text {
		if r < 32 {
			return false
		}
	}
	return true
}

// pyNumber is a decoded JSON value that Python reads as an int or a float (never a bool): its text as Python's str writes it, and
// its value. A number that is not finite is refused (every caller refuses it as out of range).
func pyNumber(v any) (json.Number, float64, bool) {
	if n, ok := runjson.Int(v); ok {
		return json.Number(strconv.FormatInt(n, 10)), float64(n), true
	}
	f, ok := runjson.Number(v)
	if !ok {
		return "", 0, false
	}
	return json.Number(pyRepr(f)), f, true
}

// pythonFloat is the text Python's float() takes (finite forms; inf and nan are refused as out of range by every caller).
var pythonFloat = regexp.MustCompile(`^[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?$`) //nolint:gochecknoglobals // a constant pattern

// pyFloat is Python's float() of a string, refused when it is not finite (every caller refuses that as out of range).
func pyFloat(text string) (float64, bool) {
	s := strings.TrimSpace(text)
	if !pythonFloat.MatchString(s) {
		return 0, false
	}
	f, err := strconv.ParseFloat(strings.ReplaceAll(s, "_", ""), 64)
	return f, err == nil
}

// pyRepr is Python's repr of a float: the shortest text that reads back, in exponent form below 1e-4 or from 1e16.
func pyRepr(f float64) string {
	switch {
	case math.IsInf(f, 1):
		return "inf"
	case math.IsInf(f, -1):
		return "-inf"
	case math.IsNaN(f):
		return "nan"
	case f == 0:
		if math.Signbit(f) {
			return "-0.0"
		}
		return "0.0"
	}
	sci := strconv.FormatFloat(f, 'e', -1, 64)
	exp, _ := strconv.Atoi(sci[strings.IndexByte(sci, 'e')+1:])
	if exp < -4 || exp >= 16 {
		return sci
	}
	text := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.Contains(text, ".") {
		text += ".0"
	}
	return text
}
