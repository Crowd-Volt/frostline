package typing

import (
	"slices"
	"strings"
	"unicode"
)

// Kept is what became of a typed text in a field that does not show it letter for letter.
type Kept uint8

// The kinds: only capitals or a mask's marks differ, which is the app's doing; the keyboard wrote it otherwise (curly quotes, a
// long dash, a full stop for two spaces, "the" for "teh", a shortcut written out); words or characters are gone.
const (
	Restyled Kept = iota
	Rewritten
	Missing
)

// maxCompared bounds the words of a text that are laid beside the field's: the comparison grows with the square.
const maxCompared = 1500

// Became says what became of text in a plain field that held earlier and shows value, and names the typed words that are gone.
//
// KeyLoss cannot say it: one capital the app made hides every lost word from it. "we know what they will do" that stands as "We
// know" was answered as a text the app had changed.
func Became(earlier, value, text string) (Kept, []string) {
	got := added(earlier, value, text)
	if casefold(got) == casefold(text) || formatVerdict(got, text) == "same" || numberMask(got, text) {
		return Restyled, nil
	}
	plain, typed := unstyled(got), unstyled(text)
	if letters := alnum(typed); letters != "" && letters == alnum(plain) && runes(plain) >= runes(typed) {
		return Rewritten, nil // every letter stands: a field that writes "my page" as "my-page" has lost no word
	}
	there, sent := strings.Fields(plain), strings.Fields(typed)
	if len(sent) > maxCompared || len(there) > maxCompared {
		if runes(plain) < runes(typed) {
			return Missing, nil
		}
		return Rewritten, nil
	}
	if slices.EqualFunc(there, sent, func(a, b string) bool { return bare(a) == bare(b) }) {
		return Rewritten, nil // two spaces that became ". " may be as long as before
	}
	gone, more := unmatched(there, sent)
	if len(gone) > more || runes(plain) < runes(typed) && subsequence(plain, typed) {
		return Missing, gone
	}
	return Rewritten, nil
}

// added is what value holds beyond earlier: its end, or for a caret inside the text the part with all of earlier around it.
// Without that, the words that stood behind the caret made up for the typed ones that are gone. A value that does not hold
// earlier as it stood is new as a whole.
func added(earlier, value, text string) string {
	e, v, sent := []rune(earlier), []rune(value), []rune(text)
	more := len(v) - len(e)
	first, last := len(e)-alike(e, v, true), alike(e, v, false)
	if more <= 0 || first > last {
		return strings.TrimPrefix(value, earlier)
	}
	// "what " before "we know" also reads as "hat w" behind its first letter, and "don't " before "do" as "n't do" at the end:
	// the place whose part is most like the text, the end where two are
	best, most := value, -1
	for at := last; at >= first; at-- {
		part := v[at : at+more]
		if like := alike(part, sent, false) + alike(part, sent, true); like > most {
			best, most = string(part), like
		}
	}
	return best
}

// alike is how many characters two texts share at their start, or at their end, whatever their case.
func alike(a, b []rune, end bool) int {
	n := 0
	for ; n < min(len(a), len(b)); n++ {
		x, y := a[n], b[n]
		if end {
			x, y = a[len(a)-1-n], b[len(b)-1-n]
		}
		if unicode.ToLower(x) != unicode.ToLower(y) {
			break
		}
	}
	return n
}

// numberMask reports a number that was typed with marks of its own and stands with the field's ("212 555 0142" as "(212) 555-0142"):
// every digit is there, and a mark that no keyboard writes by itself.
func numberMask(got, text string) bool {
	number := func(s string) bool {
		return strings.IndexFunc(s, func(r rune) bool { return !unicode.IsNumber(r) && !strings.ContainsRune(formatChars, r) }) < 0
	}
	return number(got) && number(text) && alnum(got) == alnum(text) && alnum(got) != "" &&
		strings.IndexFunc(got, func(r rune) bool { return strings.ContainsRune("()-+/", r) && !strings.ContainsRune(text, r) }) >= 0
}

// unstyled is a text without what a keyboard or a field changes of its looks: capitals, curly quotes, long dashes, no-break
// spaces, an ellipsis.
func unstyled(text string) string {
	out := strings.Map(func(r rune) rune {
		switch r {
		case '‘', '’', 'ʼ', '‚':
			return '\''
		case '“', '”', '„', '«', '»':
			return '"'
		case '–', '—':
			return '-'
		case '\u00a0', '\u202f':
			return ' '
		}
		return r
	}, casefold(strings.ReplaceAll(text, "…", "...")))
	for strings.Contains(out, "--") {
		out = strings.ReplaceAll(out, "--", "-")
	}
	return out
}

// bare is a word without the punctuation around it; a word of nothing else stays.
func bare(word string) string {
	if in := strings.TrimFunc(word, func(r rune) bool { return unicode.IsPunct(r) || unicode.IsSpace(r) }); in != "" {
		return in
	}
	return word
}

// unmatched lays the field's words beside the typed ones, in order: the typed words with no counterpart, and how many of the
// field's have none. A counterpart is the same word, or else one that shares half of its letters ("teh" and "the").
func unmatched(there, sent []string) (gone []string, more int) {
	pair := func(a, b string) int {
		a, b = bare(a), bare(b)
		switch {
		case a == b:
			return 3
		case 2*common(a, b) >= max(runes(a), runes(b)):
			return 2
		}
		return 0
	}
	best := make([][]int, len(sent)+1) // best[i][j]: the pairs' worth among sent[i:] and there[j:]
	for i := range best {
		best[i] = make([]int, len(there)+1)
	}
	for i := len(sent) - 1; i >= 0; i-- {
		for j := len(there) - 1; j >= 0; j-- {
			best[i][j] = max(best[i+1][j], best[i][j+1])
			if worth := pair(sent[i], there[j]); worth != 0 {
				best[i][j] = max(best[i][j], best[i+1][j+1]+worth)
			}
		}
	}
	i, j := 0, 0
	for i < len(sent) && j < len(there) {
		switch worth := pair(sent[i], there[j]); {
		case worth != 0 && best[i][j] == best[i+1][j+1]+worth:
			i, j = i+1, j+1
		case best[i][j] == best[i+1][j]:
			gone, i = append(gone, sent[i]), i+1
		default:
			more, j = more+1, j+1
		}
	}
	return append(gone, sent[i:]...), more + len(there) - j
}

// common is the length of the longest common subsequence of two texts.
func common(a, b string) int {
	y := []rune(b)
	row := make([]int, len(y)+1)
	for _, r := range a {
		diagonal := 0
		for j := range y {
			above := row[j+1]
			if y[j] == r {
				row[j+1] = diagonal + 1
			} else {
				row[j+1] = max(row[j+1], row[j])
			}
			diagonal = above
		}
	}
	return row[len(y)]
}
