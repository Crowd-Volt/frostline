package codemode

import (
	"slices"
	"strings"
	"unicode"
)

// How well one query word matches one method, best first. A word of the method's own name counts most, then the words an agent
// might call it (the catalog's keywords), the types its declaration names and its documentation.
const (
	scoreName    = 8
	scoreKeyword = 5
	scoreType    = 4
	scoreDoc     = 3
	scorePart    = 2 // inside a longer word, or a compound ("openLink", "wait_stable") whose parts are all words
	scoreNear    = 1 // one typo away (two from eight letters)
	fuzzyFrom    = 4 // shorter words match too much at one typo
	twoTypoFrom  = 8
)

// stopWords carry no meaning in a question such as "how do I open a deep link".
var stopWords = []string{"a", "an", "and", "do", "for", "how", "i", "in", "is", "of", "on", "or", "the", "to", "with"}

// document is the searchable text of one method.
type document struct {
	name, keywords, types, doc map[string]bool
	text                       string // everything, for substring matches
	compact                    string // name and keywords with no separators, for "openurl" and "open_url"
}

// words splits text into lower-case words: at anything that is not a letter or digit and at camelCase boundaries. An
// identifier of several parts is also a word as a whole, so "openUrl" is openurl, open and url.
func words(text string) map[string]bool {
	result := map[string]bool{}
	for _, run := range runsOf(text) {
		result[casefold(run)] = true
		for _, part := range camelParts(run) {
			result[casefold(part)] = true
		}
	}
	return result
}

// runsOf splits text at anything that is not a letter or a digit.
func runsOf(text string) []string {
	return strings.FieldsFunc(text, func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsDigit(r) })
}

func camelParts(run string) []string {
	var parts []string
	runes := []rune(run)
	start := 0
	for i := 1; i < len(runes); i++ {
		if unicode.IsUpper(runes[i]) && !unicode.IsUpper(runes[i-1]) {
			parts = append(parts, string(runes[start:i]))
			start = i
		}
	}
	return append(parts, string(runes[start:]))
}

// squash drops everything but letters and digits.
func squash(text string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			return r
		}
		return -1
	}, casefold(text))
}

// queryTerms are the query's words as typed (case kept for camelCase), without stop words unless nothing else is left.
func queryTerms(query string) []string {
	all := pythonFields(query)
	meaningful := make([]string, 0, len(all))
	for _, term := range all {
		if !slices.Contains(stopWords, casefold(term)) {
			meaningful = append(meaningful, term)
		}
	}
	if len(meaningful) == 0 {
		return all
	}
	return meaningful
}

// score is how well term matches d: 0 is not at all. whole reports a match on a complete word.
func (d *document) score(term string) (points int, whole bool) {
	folded := casefold(term)
	for _, tier := range []struct {
		words  map[string]bool
		points int
	}{{d.name, scoreName}, {d.keywords, scoreKeyword}, {d.types, scoreType}, {d.doc, scoreDoc}} {
		if tier.words[folded] {
			return tier.points, true
		}
	}
	// "tap-label" is d.tap's own words; another method's documentation saying both words somewhere ranks below that.
	if hasAll(runsOf(term), d.name, d.keywords) {
		return scoreDoc, false
	}
	if strings.Contains(d.text, folded) {
		return scorePart, false
	}
	compact := squash(term)
	if len(compact) >= fuzzyFrom && strings.Contains(d.compact, compact) {
		return scorePart, false
	}
	if hasAll(runsOf(term), d.name, d.keywords, d.types, d.doc) {
		return scorePart, false
	}
	switch {
	case near(compact, d.name):
		return scoreNear + 1, false // a typo of the method's own name outranks one of a word in its documentation
	case near(compact, d.keywords, d.types, d.doc):
		return scoreNear, false
	}
	return 0, false
}

// hasAll reports whether a term is a compound ("openLink", "open_link") of two or more parts, each a word of one of the
// vocabularies.
func hasAll(runs []string, vocabularies ...map[string]bool) bool {
	count := 0
	for _, run := range runs {
		for _, part := range camelParts(run) {
			folded := casefold(part)
			if !slices.ContainsFunc(vocabularies, func(words map[string]bool) bool { return words[folded] }) {
				return false
			}
			count++
		}
	}
	return count > 1
}

// near reports a word one typo from term (two when term is long).
func near(term string, vocabularies ...map[string]bool) bool {
	length := len([]rune(term))
	if length < fuzzyFrom {
		return false
	}
	allowed := 1
	if length >= twoTypoFrom {
		allowed = 2
	}
	for _, vocabulary := range vocabularies {
		for word := range vocabulary {
			if len([]rune(word)) >= fuzzyFrom && typos(term, word) <= allowed {
				return true
			}
		}
	}
	return false
}

// typos is the edit distance in which swapping two neighbouring letters is one edit.
func typos(a, b string) int {
	left, right := []rune(a), []rune(b)
	rows := make([][]int, len(left)+1)
	for i := range rows {
		rows[i] = make([]int, len(right)+1)
		rows[i][0] = i
	}
	for j := range rows[0] {
		rows[0][j] = j
	}
	for i := 1; i <= len(left); i++ {
		for j := 1; j <= len(right); j++ {
			cost := 1
			if left[i-1] == right[j-1] {
				cost = 0
			}
			rows[i][j] = min(rows[i-1][j]+1, rows[i][j-1]+1, rows[i-1][j-1]+cost)
			if i > 1 && j > 1 && left[i-1] == right[j-2] && left[i-2] == right[j-1] {
				rows[i][j] = min(rows[i][j], rows[i-2][j-2]+1)
			}
		}
	}
	return rows[len(left)][len(right)]
}
