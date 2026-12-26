//go:build linux

package run

import (
	"strings"
	"unicode/utf8"

	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
	"frostline/domain/nextstep"
)

// wayKeys are the fields of a next step in a reply (nextstep.Said): the command, the words for a person and the other commands.
func wayKeys() []string { return []string{"next", "hint", "or"} }

// way puts a next step into a reply. The steps of this package name their phone themselves or are about none.
func way(reply map[string]any, step nextstep.Step) map[string]any {
	said := step.Said("")
	if said.Next != "" {
		reply["next"] = said.Next
	}
	if said.Hint != "" {
		reply["hint"] = said.Hint
	}
	if len(said.Or) != 0 {
		or := make([]any, len(said.Or))
		for i, command := range said.Or {
			or[i] = command
		}
		reply["or"] = or
	}
	return reply
}

// hasWay says that a reply names a way on.
func hasWay(reply map[string]any) bool {
	return runjson.Truthy(reply["next"]) || runjson.Truthy(reply["hint"])
}

// keepWay copies the parts of a next step that read allows, each whole or not at all.
func keepWay(dst, src map[string]any, read func(value any) (string, bool)) {
	for _, key := range []string{"next", "hint"} {
		if text, ok := read(src[key]); ok {
			dst[key] = text
		}
	}
	others, _ := src["or"].([]any)
	var kept []any
	for _, other := range others {
		if text, ok := read(other); ok {
			kept = append(kept, text)
		}
	}
	if len(kept) != 0 {
		dst["or"] = kept
	}
}

// shortText reads a text of a reply that is private otherwise: one that is printable, not long, and passes allowed (nil: all do).
func shortText(allowed func(string) bool) func(any) (string, bool) {
	return func(value any) (string, bool) {
		text, ok := value.(string)
		return text, ok && text != "" && utf8.RuneCountInString(text) <= 400 && printable(text) && (allowed == nil || allowed(text))
	}
}

// cleanNext passes a verb's next step through SafeCommand and SafeNext: the one choke point of what a script reads. What stands under next or or
// and is no command joins the hint. A `next` that is a number pages.
func (b *Broker) cleanNext(record map[string]any) {
	if _, pages := runjson.Int(record["next"]); pages {
		return
	}
	said := pick(record, wayKeys()...)
	for key := range said {
		delete(record, key)
	}
	var hints []string // words for a person, wherever they stood
	keepHint := func(value any) {
		if words, ok := runverbs.SafeNext(value, b.scoped); ok {
			hints = append(hints, words)
		}
	}
	keepHint(said["hint"])
	delete(said, "hint")
	keepWay(record, said, func(value any) (string, bool) {
		if line, isText := value.(string); isText && !nextstep.IsCommand(line) {
			keepHint(line)
			return "", false
		}
		return runverbs.SafeCommand(value, b.scoped)
	})
	if len(hints) != 0 {
		record["hint"] = strings.Join(hints, "; ")
	}
}
