package logs

import "testing"

// A script's grep finds what an agent means by it: a text, or the pattern that --grep takes ("Library not loaded|GreensKit"
// found nothing in a log that held both).
func TestFilter(t *testing.T) {
	const loader = "dyld[7]: Library not loaded: @rpath/GreensKit.framework/GreensKit"
	for _, c := range []struct {
		grep, line string
		want       bool
	}{
		{"Library not loaded", loader, true},
		{"Library not loaded|GreensKit", loader, true},
		{"crash|GreensKit", loader, true},
		{"crash|fatal", loader, false},
		{"dyld.*GreensKit", loader, true},
		{"GreensKit.*dyld", loader, false},
		{"library not loaded", loader, false},
		{"a|b", "the text a|b itself", true},
		{"[App] ready", "[App] ready", true},
		{"[App] ready", "p ready", false},
		{"save (3)", "save 3", false},
		{"a.c", "abc", false},
		{"(a|b", "a", false},
		{"(a|b", "x(a|by", true},
		{"a|", "nothing of it", false},
		{".*", "any", false},
		{".*", "the text .* itself", true},
	} {
		if got := Filter(c.grep)(c.line); got != c.want {
			t.Errorf("%q in %q: %v", c.grep, c.line, got)
		}
	}
}
