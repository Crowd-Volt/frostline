package typing

import (
	"slices"
	"strings"
	"unicode/utf16"
)

// FormattedEcho finds the one formatted field that echoes prefix after its starting content, among every field of the read
// or, with field set, that one alone. text is the whole text being typed.
func FormattedEcho(before, after *Values, prefix, text string, field *Field) (Field, bool) {
	if !isAlnum(text) {
		return Field{}, false
	}
	for _, i := range after.Fields() {
		if v := after.Text(i); IsSecure(v) && v != before.Text(i) {
			return Field{}, false
		}
	}
	candidates := after.Fields()
	if field != nil {
		candidates = []Field{*field}
	}
	var hits []Field
	for _, i := range candidates {
		v, base := after.Text(i), before.Text(i)
		if v == "" || strings.IndexFunc(base, func(r rune) bool {
			return !isAlnumRune(r) && !strings.ContainsRune(formatChars, r)
		}) >= 0 {
			continue
		}
		// A formatter can move punctuation around the starting value. Its letters and digits still have to be present ahead
		// of the newly typed prefix.
		if formatVerdict(v, alnum(base)+prefix) == "same" {
			hits = append(hits, i)
		}
	}
	if len(hits) != 1 {
		return Field{}, false
	}
	return hits[0], true
}

// ExpandedEcho confirms a new key in a plain field with an app-supplied suffix. A completion can leave the insertion point
// before the suffix or at the end: the accumulated literal prefix is checked for the former, the previous echo plus the new
// key for the latter. For a mid-field insertion the new key is confirmed at the observer's insertion point (caret, in
// UTF-16 units) with the preceding text preserved. A run of the current key alone is ambiguous with multiple deliveries.
func ExpandedEcho(previous, value, base, prefix string, expanded bool, caret func(value string) (int, bool)) bool {
	if value == previous || IsSecure(value) || IsSecure(previous) || prefix == "" {
		return false
	}
	typed := []rune(prefix)
	key := typed[len(typed)-1]
	other := func(suffix string) bool { return strings.IndexFunc(suffix, func(r rune) bool { return r != key }) >= 0 }
	for _, expected := range []string{base + prefix, prefix} {
		if strings.HasPrefix(value, expected) && !strings.HasPrefix(previous, expected) && other(value[len(expected):]) {
			return true
		}
	}
	expected := previous + string(key)
	if expanded && strings.HasPrefix(value, expected) {
		return value == expected || other(value[len(expected):])
	}
	v, p := []rune(value), []rune(previous)
	margin := 1
	if expanded {
		margin = 0
	}
	if len(v) <= len(p)+margin {
		return false
	}
	// The key must be the first difference from the last echo. A value that differs only by repeated copies of this key is
	// not evidence of app completion.
	start := min(len(p), len(v))
	for j := range min(len(p), len(v)) {
		if p[j] != v[j] {
			start = j
			break
		}
	}
	if start == len(v) || v[start] != key || !slices.ContainsFunc(v[start:], func(r rune) bool { return r != key }) {
		return false
	}
	offset, ok := caret(value)
	return ok && offset == UTF16Len(string(v[:start+1]))
}

// UTF16Len is a text's length in UTF-16 units, the unit of the observer's caret offsets.
func UTF16Len(text string) int { return len(utf16.Encode([]rune(text))) }
