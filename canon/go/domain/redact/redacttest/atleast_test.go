package redacttest

import "testing"

func TestShows(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		got, want string
		ok        bool
	}{
		{"a <redacted> b", "a <redacted> b", true},
		{"a <redacted>", "a secret b", true},
		{"<redacted> b", "a secret b", true},
		{"a <redacted> b", "a secret b", true},
		{"<redacted>", "Bearer <redacted>", true},
		{"<redacted>", "<redacted-jwt>", true},
		{"a secret b", "a <redacted> b", false},
		{"a <redacted> t b", "a <redacted> b", false},
		{"a <redacted> b", "a secret b and more", false},
		{"x <redacted>", "a secret b", false},
		{"ab <redacted> ab", "ab", false},
	} {
		if Shows(c.got, c.want) != c.ok {
			t.Errorf("Shows(%q, %q) = %v", c.got, c.want, !c.ok)
		}
	}
}
