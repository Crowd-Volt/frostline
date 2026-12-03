package argparse

import (
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"

	"frostline/schema"
)

var (
	duration      = regexp.MustCompile(`^\s*(?:(?:app|wall)\s*:\s*)?\d+(?:\.\d+)?\s*(?:ms|s)?\s*$`)
	ref           = regexp.MustCompile(`^@?e([1-9][0-9]{0,3})(?:~[sg]([1-9][0-9]{0,15}))?$`)
	clock         = regexp.MustCompile(`^(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9]$`)
	signedDecimal = regexp.MustCompile(`^[+-]?\d(?:_?\d)*$`)
)

const minutesWhy = "--minutes takes a whole number of wall-clock minutes from 1 to 1440 (24 h); the session ends then. At --time-scale N that is minutes/N of app time: at scale 8, 60 wall minutes are 7.5 app minutes"

func convertOne(a *schema.Argument, raw string) (any, string) {
	value := strings.TrimSpace(raw)
	decimal := strings.ReplaceAll(value, "_", "")
	parseInt := func() (int64, bool) {
		i, err := strconv.ParseInt(decimal, 10, 64)
		return i, err == nil && signedDecimal.MatchString(value)
	}
	parseFloat := func() (float64, bool) {
		f, err := strconv.ParseFloat(value, 64)
		valid := err == nil && !strings.ContainsAny(value, "xXpP")
		return f, valid
	}
	switch a.Type {
	case "str":
		return raw, ""
	case "int":
		i, ok := parseInt()
		if ok {
			return i, ""
		}
	case "<lambda>":
		i, err := strconv.ParseInt(decimal, 8, 64)
		if err == nil {
			return i, ""
		}
	case "float":
		if f, ok := parseFloat(); ok {
			return f, ""
		}
	case "tap_target":
		// tap's first positional: a ref (@e1~s1 from `look --only`), a coordinate, or else the label to tap
		if groups := ref.FindStringSubmatch(value); groups != nil {
			result := "@e" + groups[1]
			if groups[2] != "" {
				result += "~s" + groups[2]
			}
			return result, ""
		}
		if f, ok := parseFloat(); ok && !math.IsInf(f, 0) && !math.IsNaN(f) {
			return f, ""
		}
		return raw, ""
	case "dur_syntax", "dur_ms":
		if !duration.MatchString(raw) {
			return nil, repr(raw) + ": use a number, 800ms, 1.5s, app:4s or wall:64s"
		}
		if f, ok := parseFloat(); ok {
			return f, ""
		}
		return value, ""
	case "minutes":
		i, ok := parseInt()
		if !ok {
			return nil, repr(raw) + " is not a whole number. " + minutesWhy
		}
		if i < 1 || i > 1440 {
			return nil, fmt.Sprintf("%d is outside 1..1440. %s", i, minutesWhy)
		}
		return i, ""
	case "status_bar_time":
		if !clock.MatchString(raw) {
			return nil, "use a 24-hour time, for example 9:41 or 09:41"
		}
		return raw, ""
	case "_rect_arg":
		parts := strings.Split(raw, ",")
		rect := make([]int64, 0, 4)
		for _, part := range parts {
			coordinate, err := strconv.ParseFloat(strings.TrimSpace(part), 64)
			if err != nil || math.IsNaN(coordinate) || math.IsInf(coordinate, 0) || math.Abs(coordinate) >= math.MaxInt64 {
				break
			}
			rect = append(rect, int64(coordinate))
		}
		if len(parts) == 4 && len(rect) == 4 && rect[2] > 0 && rect[3] > 0 {
			return rect, ""
		}
		return nil, "a rectangle is X,Y,W,H in points, e.g. 0,100,402,300 (got " + repr(raw) + ")"
	case "surprise_config":
		if configuration, ok := surpriseConfig(raw); ok {
			return configuration, ""
		}
		return nil, "invalid surprise configuration"
	}
	return nil, fmt.Sprintf("invalid %s value: %s", a.Type, repr(raw))
}

func surpriseConfig(raw string) (map[string]any, bool) {
	var config map[string]any
	if json.Unmarshal([]byte(raw), &config) != nil {
		return nil, false
	}
	masks, masksOK := config["masks"].([]any)
	keep, keepOK := config["keep"].([]any)
	_, visualOK := config["visual"].(bool)
	if !masksOK || !keepOK || !visualOK || len(masks) > 64 || len(keep) > 6 {
		return nil, false
	}
	for _, value := range masks {
		rect, ok := value.([]any)
		if !ok || len(rect) != 4 {
			return nil, false
		}
		for _, coordinate := range rect {
			number, ok := coordinate.(float64)
			if !ok || number < 0 || math.Trunc(number) != number {
				return nil, false
			}
		}
	}
	for _, value := range keep {
		label, ok := value.(string)
		if !ok || length(label) > 120 {
			return nil, false
		}
	}
	return config, true
}

func convert(a *schema.Argument, raw []string) (any, string) {
	switch a.Action {
	case "storetrue":
		return true, ""
	case "storefalse":
		return false, ""
	case "subparsers":
		return literal(a.Default), ""
	}
	if a.Nargs.Pattern == "?" && len(raw) == 0 {
		if len(a.Flags) != 0 {
			return literal(a.Const), ""
		}
		if initial, ok := literal(a.Default).(string); ok && initial != schema.Suppress {
			return convertOne(a, initial)
		}
		return literal(a.Default), ""
	}
	values := make([]any, 0, len(raw))
	for _, value := range raw {
		converted, problem := convertOne(a, value)
		if problem != "" {
			return nil, problem
		}
		if a.Nargs.Pattern != "..." && len(a.Choices) != 0 && !hasChoice(a, converted) {
			return nil, invalidChoice(a, converted)
		}
		values = append(values, converted)
	}
	if (a.Nargs.Pattern == "" || a.Nargs.Pattern == "?") && len(values) == 1 {
		return values[0], ""
	}
	return values, ""
}
