package redact

import (
	"math/rand"
	"regexp"
	"strings"
	"testing"
)

// KeyText and the precheck of the assignment rule are written by hand for speed. Each is held to the pattern it stands for.
func TestKeyTextEqualsItsPattern(t *testing.T) {
	t.Parallel()
	pattern := regexp.MustCompile(`^[` + uniSpace + `]*(?:[A-Za-z0-9+/=]*|(?:Proc-Type|DEK-Info|Version|Comment|Charset|Hash|MessageID):.*)[` +
		uniSpace + `]*$`)
	parts := []string{"", "a", "Z", "0", "+", "/", "=", " ", "\t", "\r", "\v", "\x1c", "\u00a0", "\u2003", "\u3000", "\u200b", "-", ":", ".", "é", "\xff",
		"Proc-Type:", "Version:", "Comment: x y", "Hash", "MessageID:", Redacted, "<", "_"}
	random := rand.New(rand.NewSource(11)) //nolint:gosec // test data
	for i := range 30_000 {
		var b strings.Builder
		for range random.Intn(6) {
			b.WriteString(parts[random.Intn(len(parts))])
		}
		line := b.String()
		if want := pattern.MatchString(strings.ReplaceAll(line, Redacted, "")); KeyText(line) != want {
			t.Fatalf("case %d %q: %v, the pattern says %v", i, line, !want, want)
		}
	}
}

// The precheck may let a line through that the pattern does not match, never the other way.
func TestTheAssignmentPrecheckLosesNoMatch(t *testing.T) {
	t.Parallel()
	var parts []string
	parts = append(parts, strings.Split(strings.NewReplacer("[_-]?", "_", "?", "").Replace(secretNames), "|")...)
	for _, name := range parts[:len(parts):len(parts)] {
		parts = append(parts, strings.ReplaceAll(name, "_", ""), strings.ReplaceAll(name, "_", "-"), strings.ToUpper(name))
	}
	parts = append(parts, "=", ":", "%3d", "%3A", `=`, `\\u003D`, `"`, `'`, `\"`, `\\\"`, "%22", " ", "\t", "\n", "\v", "x", "s", "2", "_")
	random := rand.New(rand.NewSource(13)) //nolint:gosec // test data
	matched := 0
	for i := range 60_000 {
		var b strings.Builder
		for range 1 + random.Intn(5) {
			b.WriteString(parts[random.Intn(len(parts))])
		}
		line := []byte(b.String())
		if !assignHead.Match(line) {
			continue
		}
		matched++
		if !mayAssign(lowerASCII(line)) {
			t.Fatalf("case %d %q: the pattern matches and the precheck says it cannot", i, line)
		}
	}
	if matched < 2_000 {
		t.Fatalf("only %d lines the pattern matches", matched)
	}
}
