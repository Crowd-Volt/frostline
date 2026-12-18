package observe

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"strings"
	"unicode"
)

// Python-compatible text helpers: the labels, fingerprints and JSON the Python CLI wrote and read, which the Go verbs keep byte for
// byte (the run's last-action record and the label comparison of every selector).

// FoldRune is str.casefold of one character.
func FoldRune(r rune) string {
	if folded, ok := foldExceptions[r]; ok {
		return folded
	}
	return string(unicode.ToLower(r))
}

// FoldLabel is Python's fold_label: the label with typographic quotes and spaces made plain, case-folded (full folding: sharp s is ss),
// and stripped of the whitespace str.strip removes.
func FoldLabel(label string) string {
	var out strings.Builder
	for _, r := range label {
		switch r {
		case 0x2018, 0x2019, 0x201a, 0x201b, 0x2032, 0x02bc: // typographic single quotes
			out.WriteByte('\'')
		case 0x201c, 0x201d, 0x201e, 0x201f, 0x2033: // typographic double quotes
			out.WriteByte('"')
		default:
			if foldSpace(r) {
				out.WriteByte(' ')
			} else {
				out.WriteString(FoldRune(r))
			}
		}
	}
	return strings.TrimFunc(out.String(), isPySpace)
}

// foldSpace says whether FoldLabel reads r as a plain space: the no-break, figure, thin and narrow no-break spaces.
func foldSpace(r rune) bool { return r == 0x00a0 || r == 0x2007 || r == 0x2009 || r == 0x202f }

// isPySpace is str.isspace for one character: the Unicode white space, and the four separators Python adds.
func isPySpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

// EvidenceKey is Python's evidence_node_key: the salted digest of [folded name, class, identifier] as json.dumps writes it (an
// empty class or identifier is None).
func EvidenceKey(name, class, id, salt string) string {
	var key bytes.Buffer
	key.WriteByte('[')
	WritePyString(&key, FoldLabel(name))
	key.WriteString(", ")
	WritePyOptional(&key, class)
	key.WriteString(", ")
	WritePyOptional(&key, id)
	key.WriteByte(']')
	return EvidenceDigest(salt, key.String())
}

// EvidenceDigest is Python's evidence_digest: sha256 of the salt and the value, in hex.
func EvidenceDigest(salt, value string) string {
	sum := sha256.Sum256([]byte(salt + value))
	return hex.EncodeToString(sum[:])
}

// WritePyOptional writes a string as WritePyString does, and an empty one as null (Python's None).
func WritePyOptional(out *bytes.Buffer, text string) {
	if text == "" {
		out.WriteString("null")
		return
	}
	WritePyString(out, text)
}

// WritePyString writes a string as json.dumps does with ensure_ascii: everything outside space..~ is a \u escape (a surrogate pair
// above the BMP), with the short escapes for quote, backslash and the control characters Python names.
func WritePyString(out *bytes.Buffer, text string) {
	out.WriteByte('"')
	for _, r := range text {
		switch {
		case r == '"' || r == '\\':
			out.WriteByte('\\')
			out.WriteRune(r)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\r':
			out.WriteString(`\r`)
		case r == '\t':
			out.WriteString(`\t`)
		case r == '\b':
			out.WriteString(`\b`)
		case r == '\f':
			out.WriteString(`\f`)
		case r >= ' ' && r <= '~':
			out.WriteRune(r)
		case r > 0xFFFF:
			r -= 0x10000
			_, _ = fmt.Fprintf(out, `\u%04x\u%04x`, 0xD800+(r>>10), 0xDC00+(r&0x3FF))
		default:
			_, _ = fmt.Fprintf(out, `\u%04x`, r)
		}
	}
	out.WriteByte('"')
}

// PyRepr is repr(str): single quotes unless the text has a single quote and no double quote, the backslash escapes Python writes,
// and every character outside the printable ones as \x, \u or \U.
func PyRepr(text string) string {
	quote := '\''
	if strings.ContainsRune(text, '\'') && !strings.ContainsRune(text, '"') {
		quote = '"'
	}
	var out strings.Builder
	out.WriteRune(quote)
	for _, r := range text {
		switch {
		case r == quote || r == '\\':
			out.WriteByte('\\')
			out.WriteRune(r)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\r':
			out.WriteString(`\r`)
		case r == '\t':
			out.WriteString(`\t`)
		case r == ' ' || r > ' ' && r < 0x7f || r > 0xa0 && unicode.IsPrint(r):
			out.WriteRune(r)
		case r < 0x100:
			fmt.Fprintf(&out, `\x%02x`, r)
		case r < 0x10000:
			fmt.Fprintf(&out, `\u%04x`, r)
		default:
			fmt.Fprintf(&out, `\U%08x`, r)
		}
	}
	out.WriteRune(quote)
	return out.String()
}
