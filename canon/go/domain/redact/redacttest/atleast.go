// Package redacttest holds the one check the scrubber's oracles share. Python's recorded answers are the floor: Go may hide more of a
// text than Python did, never show what Python hid.
package redacttest

import (
	"encoding/json"
	"reflect"
	"strings"
)

const marker = "<redacted>"

// Shows says every piece got shows between its markers stands in what want shows, in the same order, and that got starts and ends
// with want's own start and end unless it hid them. The console filter's <redacted-jwt> is a marker like any other.
func Shows(got, want string) bool {
	if got == want {
		return true
	}
	plain := strings.NewReplacer("<redacted-jwt>", marker)
	got, want = plain.Replace(got), plain.Replace(want)
	shown := strings.ReplaceAll(want, marker, "\x00") // want's markers are no text it shows
	pieces := strings.Split(got, marker)
	at := 0
	for i, piece := range pieces {
		switch {
		case piece == "":
		case i == 0:
			if !strings.HasPrefix(shown, piece) {
				return false
			}
			at = len(piece)
		case i == len(pieces)-1:
			return len(shown)-len(piece) >= at && strings.HasSuffix(shown, piece)
		default:
			j := strings.Index(shown[at:], piece)
			if j < 0 {
				return false
			}
			at += j + len(piece)
		}
	}
	return true
}

// AtLeast is Shows over two JSON values: the same keys and list lengths, every string as Shows has it, everything else equal.
func AtLeast(got, want json.RawMessage) bool {
	var g, w any
	return json.Unmarshal(got, &g) == nil && json.Unmarshal(want, &w) == nil && atLeast(g, w)
}

func atLeast(got, want any) bool {
	switch w := want.(type) {
	case string:
		g, ok := got.(string)
		return ok && Shows(g, w)
	case []any:
		g, ok := got.([]any)
		if !ok || len(g) != len(w) {
			return false
		}
		for i := range w {
			if !atLeast(g[i], w[i]) {
				return false
			}
		}
		return true
	case map[string]any:
		g, ok := got.(map[string]any)
		if !ok || len(g) != len(w) {
			return false
		}
		for key := range w {
			if !atLeast(g[key], w[key]) {
				return false
			}
		}
		return true
	}
	return reflect.DeepEqual(got, want)
}
