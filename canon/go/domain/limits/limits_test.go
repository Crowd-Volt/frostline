package limits

import (
	"math"
	"testing"
)

// decode replaces each maximal invalid subpart with one U+FFFD, as bytes.decode('utf-8', 'replace') does (the cases
// are Python's own answers).
func TestDecodeIsPythonReplace(t *testing.T) {
	for in, want := range map[string]string{
		"A\xff\xfe\xc3B":     "A���B",
		"\xe2\x82A":          "�A",
		"\xe0\x80x":          "��x",
		"\xed\xa0\x80":       "���",
		"\xf0\x90\x80":       "�",
		"\xf4\x90\x80\x80":   "����",
		"\xc0\xaf":           "��",
		"\xf0\x9f\x98\x80ok": "😀ok",
		"�":                  "�",
	} {
		if got := decode([]byte(in)); got != want {
			t.Errorf("%q: %q, want %q", in, got, want)
		}
	}
}

// A bad byte inside a field value counts as one character there, as in Python.
func TestFieldTruncationCountsReplacements(t *testing.T) {
	r, ok := ParseLine([]byte("name=live-scenes lane=ab\xff\xfecdefghijklmnopq n=1"))
	if !ok || r.Lane != "ab\uFFFD\uFFFDcdefghijklmn" {
		t.Fatalf("%q %v", r.Lane, ok)
	}
}

func TestCountsSaturate(t *testing.T) {
	if saturatingAdd(math.MaxInt64-1, 5) != math.MaxInt64 || saturatingAdd(math.MinInt64+1, -5) != math.MinInt64 ||
		saturatingAdd(2, 3) != 5 {
		t.Fatal("saturation")
	}
	rows := []Row{{Name: "x", Action: "hit", N: math.MaxInt64}, {Name: "x", Action: "hit", N: 7, Proc: "other"}}
	if e := Aggregate(rows); e[0].Count != math.MaxInt64 {
		t.Fatalf("%d", e[0].Count)
	}
}

func TestParseLineRefusesNonLimitLines(t *testing.T) {
	for _, l := range []string{"", "name=", "name=BAD", "lane=x n=1", "name=-x"} {
		if _, ok := ParseLine([]byte(l)); ok {
			t.Errorf("%q parsed", l)
		}
	}
	if r, ok := ParseLine([]byte("frostline-limit-hit name=live-scenes n=0 action=")); !ok || r.N != 1 || r.Action != "hit" {
		t.Fatalf("%+v %v", r, ok)
	}
}
