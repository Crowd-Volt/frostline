package observe

import (
	"fmt"
	"strings"
)

// NoiseNote says, in words, what the default look left out and how to list it; "" when it left nothing out.
func NoiseNote(hidden map[string]int) string {
	var parts []string
	for _, reason := range [...]struct{ key, words string }{
		{"covered", "covered by a sheet or another view"}, {"keyboard_key", "keyboard keys"}, {"identifier_only", "text that is only an identifier"},
		{"repeated", "repeats of a text already listed"},
	} {
		if n := hidden[reason.key]; n > 0 {
			parts = append(parts, fmt.Sprintf("%d %s", n, reason.words))
		}
	}
	if len(parts) == 0 {
		return ""
	}
	return "Left out: " + strings.Join(parts, ", ") + ". Pass --raw to list them."
}

// KeepRoles keeps the labels a look --only scope names: buttons are everything that does something, fields the fields, text the text.
// The summary holds the whole screen's labels; LabelCount is the screen's count of that scope, and at most limit of them are listed
// (nil: all).
func (s *LabelSummary) KeepRoles(scope string, limit *int) {
	kept := s.Labels[:0:0]
	for i := range s.Labels {
		switch role := s.Labels[i].Role; {
		case scope == "all", scope == "buttons" && role != "text" && role != "field", scope == "fields" && role == "field", scope == "text" && role == "text":
			kept = append(kept, s.Labels[i])
		}
	}
	s.LabelCount = len(kept)
	if limit != nil && len(kept) > max(0, *limit) {
		if s.Hidden == nil {
			s.Hidden = make(map[string]int)
		}
		s.Hidden["over_limit"] = len(kept) - max(0, *limit)
		kept = kept[:max(0, *limit)]
	}
	s.Labels = kept
}
