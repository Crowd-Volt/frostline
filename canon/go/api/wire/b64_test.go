package wire

import (
	"regexp"
	"testing"
)

// reB64 is the grammar's original spelling of a b64 member. isB64 must accept exactly its language.
var reB64 = regexp.MustCompile(`^"([A-Za-z0-9+/]{4})*([A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?"$`)

// Every string of up to 6 bytes (one quoted group) over letters, a digit, a symbol, the pad, the quote, an escape and bytes
// outside the alphabet gets the regexp's answer, and so do the longer cases below; FuzzIsB64 goes further.
func TestIsB64IsTheRegexpsLanguage(t *testing.T) {
	letters := []byte{'A', 'z', '9', '/', '=', '"', '\\', '\n', 0x80}
	var walk func(v []byte)
	walk = func(v []byte) {
		if got, want := isB64(v), reB64.Match(v); got != want {
			t.Fatalf("%q: isB64 %v, the regexp %v", v, got, want)
		}
		if len(v) == 6 {
			return
		}
		for _, c := range letters {
			walk(append(v, c))
		}
	}
	walk(nil)
	for _, v := range []string{`""`, `"QUJD"`, `"QUI="`, `"QQ=="`, `"QUJDRA=="`, `"QUJDREU="`, `"QUJDREVG"`, `"QQ==QUJD"`, `"QUJD=QUJ"`, `"Q==="`, `"===="`, `"QUJD`, `QUJD"`, `"`, `"QUJ\nD"`, `"QU-D"`} {
		if got, want := isB64([]byte(v)), reB64.MatchString(v); got != want {
			t.Fatalf("%s: isB64 %v, the regexp %v", v, got, want)
		}
	}
}

// FuzzIsB64: any input gets the regexp's answer, quoted or not.
// Run: go test ./api/wire -run '^$' -fuzz FuzzIsB64 -fuzztime 2m
func FuzzIsB64(f *testing.F) {
	for _, s := range []string{`"QUJD"`, `"QUI="`, `"QQ=="`, `"Q==="`, `""`} {
		f.Add([]byte(s))
	}
	f.Fuzz(func(t *testing.T, b []byte) {
		for _, v := range [][]byte{b, append(append([]byte{'"'}, b...), '"')} {
			if got, want := isB64(v), reB64.Match(v); got != want {
				t.Fatalf("%q: isB64 %v, the regexp %v", v, got, want)
			}
		}
	})
}
