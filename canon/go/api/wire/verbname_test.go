package wire

import (
	"regexp"
	"strings"
	"testing"
)

// validVerb accepts exactly what the wire's verb grammar names: one word, or two words for a path verb.
func TestValidVerbIsTheVerbGrammar(t *testing.T) {
	grammar := regexp.MustCompile(`^[a-z_][a-z0-9_-]{0,39}( [a-z][a-z0-9-]{0,39})?$`)
	for _, verb := range []string{"tap", "_runtime", "state clear", "device open-url", "a", "x9-_", strings.Repeat("a", 40),
		strings.Repeat("a", 41), "", " ", "Tap", "9tap", "-x", "state  clear", "state clear x", "state _x", "state Clear", "state ",
		" state", "state 9x", "state x_y", "tap\n", strings.Repeat("a", 40) + " " + strings.Repeat("b", 40), "a " + strings.Repeat("b", 41)} {
		if got, want := validVerb(verb), grammar.MatchString(verb); got != want {
			t.Errorf("%q: %v, the grammar says %v", verb, got, want)
		}
	}
}
