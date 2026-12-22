package typing

import "testing"

// ExpandedEcho takes a new key for landed only when the field changed to show it: with the app's completion after it, at the end, or at
// the observer's insertion point. An unchanged field, a secure one and a run of the key alone prove nothing.
func TestExpandedEchoNeedsAChangeThatShowsTheKey(t *testing.T) {
	t.Parallel()
	at := func(offset int) func(string) (int, bool) { return func(string) (int, bool) { return offset, true } }
	none := func(string) (int, bool) { return 0, false }
	for name, c := range map[string]struct {
		caret                         func(string) (int, bool)
		previous, value, base, prefix string
		expanded, want                bool
	}{
		"a completion after the prefix":         {none, "g", "gmail.com", "", "gm", false, true},
		"the same, after what the field held":   {none, "to: g", "to: gmail.com", "to: ", "gm", false, true},
		"the next key at the end":               {none, "gmail", "gmaild", "", "gd", true, true},
		"the next key at the caret":             {at(3), "ab--", "abc--", "x", "c", true, true},
		"the caret is somewhere else":           {at(1), "ab--", "abc--", "x", "c", true, false},
		"an unchanged field":                    {at(9), "gmail.com", "gmail.com", "", "gm", true, false},
		"nothing typed yet":                     {at(1), "g", "gmail.com", "", "", true, false},
		"only more copies of the key":           {at(3), "a", "aaa", "", "a", false, false},
		"a changed field without the typed key": {at(2), "ab", "zz", "", "c", true, false},
	} {
		if got := ExpandedEcho(c.previous, c.value, c.base, c.prefix, c.expanded, c.caret); got != c.want {
			t.Errorf("%s: %v, want %v", name, got, c.want)
		}
	}
}
