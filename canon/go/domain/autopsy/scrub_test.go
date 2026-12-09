package autopsy

import (
	"strings"
	"testing"
)

// A launch's child-variable file (frames/.fl-child-env) holds NAME<TAB>value lines, a shape the assignment rules of
// redact.Scrub (name=value, name: value) do not see. The scrubber hides the value of that shape too, wherever the line came from.
func TestScrubHidesTabSeparatedVariables(t *testing.T) {
	s := scrubber{}
	for in, want := range map[string]string{
		"API_TOKEN\thunter2tabvalue":                    "API_TOKEN\t<redacted>",
		"first line\nDB_PASS\tswordfishtab\nlast":       "first line\nDB_PASS\t<redacted>\nlast",
		"_x1\tvalue with spaces\ttabs":                  "_x1\t<redacted>",
		"9NAME\tnot a variable name":                    "9NAME\tnot a variable name",
		"two words\tkept":                               "two words\tkept",
		"linux-display job\tkept (not a variable name)": "linux-display job\tkept (not a variable name)",
	} {
		if got := s.text(in, -1); got != want {
			t.Errorf("text(%q) = %q, want %q", in, got, want)
		}
	}
	if got := s.text("API_TOKEN\thunter2tabvalue", 12); strings.Contains(got, "hunter2") {
		t.Errorf("a cut answer quotes the value: %q", got)
	}
}
