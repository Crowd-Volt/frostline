package locator

import (
	"errors"
	"regexp"
	"slices"
	"strings"
)

// ErrEmptyQuery reports an empty scored locator query.
var ErrEmptyQuery = errors.New("locate requires a non-empty query")

type query struct {
	label, full, role, relation, anchor string
	positions                           []string
	ordinal                             int
	hasOrdinal                          bool
}

// Parse extracts deterministic structural hints and retains the remaining words as the label.
func parse(text string, relative *regexp.Regexp) query {
	head := text
	q := query{full: fold(text)}
	if match := relative.FindStringSubmatchIndex(text); match != nil {
		head = text[:match[0]]
		q.relation = strings.Join(strings.Fields(strings.ToLower(text[match[2]:match[3]])), " ")
		q.anchor = fold(strings.Trim(text[match[4]:match[5]], " \"'"))
	}
	var label []string
	for _, word := range strings.Fields(fold(head)) {
		if ordinal, ok := ordinalWord(word); ok && !q.hasOrdinal {
			q.ordinal, q.hasOrdinal = ordinal, true
			continue
		}
		if position := positionWord(word); position != "" {
			if !slices.Contains(q.positions, position) {
				q.positions = append(q.positions, position)
			}
			continue
		}
		if role := roleWord(word); role != "" && q.role == "" {
			q.role = role
			continue
		}
		switch word {
		case "the", "a", "an", "of", "at", "in", "on", "to", "by", "for", "row", "item", "control", "element":
		default:
			label = append(label, word)
		}
	}
	q.label = strings.Join(label, " ")
	if q.label == "" && q.role == "back" {
		q.label = "back"
	}
	return q
}

func ordinalWord(word string) (int, bool) {
	switch word {
	case "first", "1st":
		return 0, true
	case "second", "2nd":
		return 1, true
	case "third", "3rd":
		return 2, true
	case "fourth", "4th":
		return 3, true
	case "fifth", "5th":
		return 4, true
	case "last":
		return -1, true
	}
	return 0, false
}

func positionWord(word string) string {
	switch word {
	case "top", "upper":
		return "top"
	case "bottom", "lower":
		return "bottom"
	case "left", "right":
		return word
	case "center", "centre", "middle":
		return "center"
	}
	return ""
}

func roleWord(word string) string {
	switch word {
	case "button", "buttons", "btn":
		return "button"
	case "tab", "tabs":
		return "tab"
	case "field", "fields", "input", "textbox", "box":
		return "field"
	case "switch", "toggle":
		return "switch"
	case "link", "icon", "back", "heading":
		return word
	case "text", "label":
		return "text"
	}
	return ""
}

func fold(text string) string {
	var out strings.Builder
	out.Grow(len(text))
	for _, r := range text {
		switch {
		case r >= 'a' && r <= 'z', r >= '0' && r <= '9':
			out.WriteByte(byte(r))
		case r >= 'A' && r <= 'Z':
			out.WriteByte(byte(r + 'a' - 'A'))
		case r < 128:
			out.WriteByte(' ')
		default:
			out.WriteString(compatibilityFold(r))
		}
	}
	return strings.Join(strings.Fields(out.String()), " ")
}
