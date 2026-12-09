// Package invitecode is the one-time invite code a box mints for a teammate's laptop: 8 Crockford base32 symbols (40 random
// bits), printed as XXXX-XXXX in the install line. It is short because a person reads and types it; it stays safe because it
// lives 24 hours, is spent once, and every box route that takes one counts refused codes per source (api/https enroll gate).
package invitecode

import (
	"fmt"
	"io"
	"strings"
)

// Alphabet is Crockford's base32: no I, L, O or U, so a misread 1/l or 0/O still names the same code.
const Alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

// Len is the number of symbols in a code (5 bits each).
const Len = 8

// New draws a fresh code from r (crypto/rand.Reader in production), uniform over every code.
func New(r io.Reader) (string, error) {
	var b [Len * 5 / 8]byte
	if _, err := io.ReadFull(r, b[:]); err != nil {
		return "", fmt.Errorf("invite code: %w", err)
	}
	var bits uint64
	for _, v := range b {
		bits = bits<<8 | uint64(v)
	}
	out := make([]byte, Len)
	for i := Len - 1; i >= 0; i-- {
		out[i] = Alphabet[bits&31]
		bits >>= 5
	}
	return string(out), nil
}

// Valid reports whether s is a code in its canonical spelling: Len symbols of Alphabet, upper case, no separator. Every
// stored, compared or forwarded code has this spelling; Normalize makes it from what a person typed.
func Valid(s string) bool {
	if len(s) != Len {
		return false
	}
	for i := range len(s) {
		if strings.IndexByte(Alphabet, s[i]) < 0 {
			return false
		}
	}
	return true
}

// Normalize reads a code as a person may have typed it: any case, one "-" between the two halves or none, and I, L read as
// 1 and O as 0 (Crockford). It answers the canonical spelling and whether s was a code at all.
func Normalize(s string) (string, bool) {
	if len(s) == Len+1 && s[Len/2] == '-' {
		s = s[:Len/2] + s[Len/2+1:]
	}
	if len(s) != Len {
		return "", false
	}
	out := []byte(strings.ToUpper(s))
	for i, c := range out {
		switch c {
		case 'I', 'L':
			out[i] = '1'
		case 'O':
			out[i] = '0'
		}
	}
	code := string(out)
	return code, Valid(code)
}

// Display is the spelling printed for a person: XXXX-XXXX.
func Display(code string) string {
	if len(code) != Len {
		return code
	}
	return code[:Len/2] + "-" + code[Len/2:]
}
