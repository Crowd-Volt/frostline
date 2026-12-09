package invitecode

import (
	"bytes"
	"crypto/rand"
	"testing"
)

func TestNewIsCanonicalAndUsesEveryBit(t *testing.T) {
	if got, err := New(bytes.NewReader(make([]byte, 5))); err != nil || got != "00000000" {
		t.Fatalf("zero bits: %q %v", got, err)
	}
	if got, err := New(bytes.NewReader(bytes.Repeat([]byte{0xff}, 5))); err != nil || got != "ZZZZZZZZ" {
		t.Fatalf("all bits: %q %v", got, err)
	}
	if _, err := New(bytes.NewReader([]byte{1, 2})); err == nil {
		t.Fatal("a short read made a code")
	}
	seen := map[byte]bool{}
	for range 2000 {
		c, err := New(rand.Reader)
		if err != nil || !Valid(c) {
			t.Fatalf("%q %v", c, err)
		}
		for i := range len(c) {
			seen[c[i]] = true
		}
	}
	if len(seen) != len(Alphabet) {
		t.Fatalf("2000 codes used %d of %d symbols", len(seen), len(Alphabet))
	}
}

func TestNormalize(t *testing.T) {
	for in, want := range map[string]string{
		"K7Q2-9XPM": "K7Q29XPM", "k7q29xpm": "K7Q29XPM", "k7q2-9xpm": "K7Q29XPM", "IL0O-ilOo": "11001100",
	} {
		if got, ok := Normalize(in); !ok || got != want {
			t.Errorf("Normalize(%q) = %q %v, want %q", in, got, ok, want)
		}
	}
	for _, bad := range []string{"", "K7Q2", "K7Q2-9XP", "K7Q2--9XPM", "K7-Q29XPM", "K7Q2-9XPU", "K7Q29XPM1", " K7Q29XPM", "K7Q2_9XPM", "K7Q2-9XP'"} {
		if got, ok := Normalize(bad); ok {
			t.Errorf("Normalize(%q) accepted as %q", bad, got)
		}
	}
	if Valid("k7q29xpm") || Valid("K7Q2-9XPM") || !Valid("K7Q29XPM") {
		t.Fatal("Valid takes only the canonical spelling")
	}
	if Display("K7Q29XPM") != "K7Q2-9XPM" {
		t.Fatal(Display("K7Q29XPM"))
	}
}
