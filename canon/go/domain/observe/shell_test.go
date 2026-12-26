package observe_test

import (
	"strings"
	"testing"
	"unicode"

	"frostline/domain/observe"
)

func TestShellQuoteKeepsPlainWordsAndHidesControlCharacters(t *testing.T) {
	t.Parallel()
	for text, want := range map[string]string{"Save": "Save", "Sign in": "'Sign in'", "Größe": "'Größe'", "/tmp/a-b_c.app": "/tmp/a-b_c.app",
		"Don't": `'Don'"'"'t'`, "a\nb": `$'a\nb'`, "\x1bc": `$'\033c'`, "it's\n\\": `$'it\047s\n\134'`,
		"a\xffb": `$'a\377b'`} {
		if got := observe.ShellQuote(text); got != want {
			t.Errorf("ShellQuote(%q) = %s, want %s", text, got, want)
		}
	}
	if got, want := observe.ShellWords([]string{"up", "My App", "--minutes", "5"}), "up 'My App' --minutes 5"; got != want {
		t.Errorf("ShellWords: %s, want %s", got, want)
	}
	for _, text := range []string{"two\nlines", "tab\there", "\x1b[31mred", "it's\x1b\\", "\x9b1m", "\x7f", "\r"} {
		if strings.ContainsFunc(observe.ShellQuote(text), unicode.IsControl) {
			t.Errorf("ShellQuote(%q) holds a control character", text)
		}
	}
}

// The label a hint names is the app's own text.
func TestLabelHintsNameTheLabelAsOneWord(t *testing.T) {
	t.Parallel()
	seen := true
	near := func(onScreen, asked string) string {
		_, next := observe.LabelHints([]observe.Node{{Label: onScreen, Visible: &seen, Center: []float64{60, 30}}}, asked, false)
		return next.Said("").Next
	}
	if got, want := near("Continue to pay `id`", "Continue to pai `id`"), "frostline wait 'Continue to pay `id`'"; got != want {
		t.Errorf("near label: %s, want %s", got, want)
	}
	if got, want := near("Größe ändern", "Größe"), "frostline wait 'Größe' --contains"; got != want {
		t.Errorf("longer label: %s, want %s", got, want)
	}
	if got, want := near("--:--", "-- : --"), "frostline wait -- --:--"; got != want {
		t.Errorf("a label like an option: %s, want %s", got, want)
	}
}
