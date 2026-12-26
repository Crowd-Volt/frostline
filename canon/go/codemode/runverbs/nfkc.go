package runverbs

import (
	"slices"
	"strings"
)

// The Hangul syllable block and its jamo, for the algorithmic decomposition and composition (Unicode 15.0, section 3.12).
const (
	hangulBase   = 0xAC00
	hangulLBase  = 0x1100
	hangulVBase  = 0x1161
	hangulTBase  = 0x11A7
	hangulLCount = 19
	hangulVCount = 21
	hangulTCount = 28
	hangulNCount = hangulVCount * hangulTCount
	hangulCount  = hangulLCount * hangulNCount
)

// NFKC is one form for every way to write the same text: a full-width letter, a ligature or a no-break space is the plain one.
func NFKC(text string) string { return nfkc(text) }

// nfkc is unicodedata.normalize('NFKC', text): the full compatibility decomposition, the canonical ordering of the combining
// marks, then canonical composition (nfkc_tables.go holds Python's data).
func nfkc(text string) string {
	decomposed := make([]rune, 0, len(text))
	for _, r := range text {
		switch {
		case r >= hangulBase && r < hangulBase+hangulCount:
			s := r - hangulBase
			decomposed = append(decomposed, hangulLBase+s/hangulNCount, hangulVBase+s%hangulNCount/hangulTCount)
			if t := s % hangulTCount; t != 0 {
				decomposed = append(decomposed, hangulTBase+t)
			}
		default:
			if full, ok := nfkdTable[r]; ok {
				decomposed = append(decomposed, []rune(full)...)
			} else {
				decomposed = append(decomposed, r)
			}
		}
	}
	reorder(decomposed)
	return string(compose(decomposed))
}

// reorder sorts each run of combining marks (class not 0) by class, stably.
func reorder(runes []rune) {
	for i := 0; i < len(runes); {
		if cccTable[runes[i]] == 0 {
			i++
			continue
		}
		j := i
		for j < len(runes) && cccTable[runes[j]] != 0 {
			j++
		}
		slices.SortStableFunc(runes[i:j], func(a, b rune) int { return int(cccTable[a]) - int(cccTable[b]) })
		i = j
	}
}

// compose is canonical composition: each character joins the last starter when nothing between them blocks it.
func compose(runes []rune) []rune {
	out := make([]rune, 0, len(runes))
	starter := -1
	for _, r := range runes {
		class := cccTable[r]
		if starter >= 0 {
			blocked := false
			if last := len(out) - 1; last > starter {
				lastClass := cccTable[out[last]]
				blocked = lastClass == 0 || lastClass >= class
			}
			if !blocked {
				if joined, ok := composePair(out[starter], r); ok {
					out[starter] = joined
					continue
				}
			}
		}
		if class == 0 {
			starter = len(out)
		}
		out = append(out, r)
	}
	return out
}

// composePair is the primary composite of a and b, the Hangul syllables included.
func composePair(a, b rune) (rune, bool) {
	switch {
	case a >= hangulLBase && a < hangulLBase+hangulLCount && b >= hangulVBase && b < hangulVBase+hangulVCount:
		return hangulBase + ((a-hangulLBase)*hangulVCount+(b-hangulVBase))*hangulTCount, true
	case a >= hangulBase && a < hangulBase+hangulCount && (a-hangulBase)%hangulTCount == 0 &&
		b > hangulTBase && b < hangulTBase+hangulTCount:
		return a + (b - hangulTBase), true
	}
	joined, ok := composeTable[[2]rune{a, b}]
	return joined, ok
}

// nextFields is Python's str.split(): the words between runs of white space (str.isspace).
func nextFields(text string) []string { return strings.FieldsFunc(text, nextSpaceRune) }

// nextSpaceRune is Python's str.isspace for one character.
func nextSpaceRune(r rune) bool {
	switch {
	case r >= '\t' && r <= '\r', r >= 0x1C && r <= 0x20, r == 0x85, r == 0xA0, r == 0x1680, r >= 0x2000 && r <= 0x200A,
		r == 0x2028, r == 0x2029, r == 0x202F, r == 0x205F, r == 0x3000:
		return true
	}
	return false
}
