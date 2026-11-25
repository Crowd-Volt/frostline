// Package locator selects accessibility targets from typed observations.
package locator

import (
	"slices"
	"strings"
	"unicode"

	"frostline/domain/model"
)

// Identifier is the app-provided accessibility identifier.
type Identifier string

// Reference identifies an element in one observation generation.
type Reference string

// Node contains the accessibility fields used to resolve input targets.
type Node struct {
	Center             *model.Point
	ID                 Identifier
	Ref                Reference
	Label, Text, Class string
	// Frame is the node's x, y, width and height in points, zero when the guest gave none.
	Frame                   []float64
	Visible, Secure, Button bool
	// Transient marks UI that may be gone after a wait: an edit-menu item, a keyboard key, a callout or a context menu.
	Transient bool
	// StatusBar marks an item of the system status bar (clock, Wi-Fi, battery, carrier): it changes on its own, so it is never the
	// app's effect.
	StatusBar bool
}

// LabelQuery selects visible nodes by label, text or accessibility identifier.
type LabelQuery struct {
	Label    string
	Contains bool
}

// Labels returns matches in observation order. A secure placeholder selects
// secure traits without comparing the nodes' labels or text.
func Labels(nodes []Node, query LabelQuery) []int {
	want := foldLabel(query.Label)
	var matches []int
	for index := range nodes {
		node := &nodes[index]
		if !node.Visible || node.Center == nil {
			continue
		}
		if want == "<secure field>" {
			if node.Secure {
				matches = append(matches, index)
			}
			continue
		}
		for _, name := range [...]string{node.Label, node.Text, string(node.ID)} {
			if name == "" {
				continue
			}
			folded := foldLabel(name)
			if folded == want || query.Contains && strings.Contains(folded, want) {
				matches = append(matches, index)
				break
			}
		}
	}
	return matches
}

func foldLabel(label string) string {
	return strings.TrimSpace(strings.Map(func(r rune) rune {
		switch r {
		case '‘', '’', '‚', '‛', '′', 'ʼ':
			return '\''
		case '“', '”', '„', '‟', '″':
			return '"'
		case '\u00a0', '\u2007', '\u2009', '\u202f':
			return ' '
		}
		return unicode.ToLower(r)
	}, label))
}

// Pick returns the node `tap --text` aims at, as the Python verb chooses it. Exact label matches come first, and the contains
// matches only count when there is no exact one. Among the matches, a label whose words equal the query's wins; among those, a
// button wins; nth indexes that narrowed list from the first, and an index outside it takes the last, silently. The words are
// compared without case, accents, quote style and edge punctuation. ok is false when nothing matches.
func Pick(nodes []Node, query LabelQuery, nth *int64) (index int, ok bool) {
	hits := Labels(nodes, LabelQuery{Label: query.Label})
	if len(hits) == 0 && query.Contains {
		hits = Labels(nodes, query)
	}
	if len(hits) == 0 {
		return 0, false
	}
	pool := keep(hits, func(i int) bool { return sameWords(query.Label, &nodes[i]) })
	if len(pool) == 0 {
		pool = hits
	}
	if buttons := keep(pool, func(i int) bool { return nodes[i].Button }); len(buttons) > 0 {
		pool = buttons
	}
	if nth != nil && *nth >= 0 && *nth < int64(len(pool)) {
		return pool[*nth], true
	}
	return pool[len(pool)-1], true
}

func keep(indexes []int, wanted func(int) bool) []int {
	var kept []int
	for _, index := range indexes {
		if wanted(index) {
			kept = append(kept, index)
		}
	}
	return kept
}

func sameWords(query string, node *Node) bool {
	want := words(query)
	for _, name := range [...]string{node.Label, node.Text, string(node.ID)} {
		if slices.Equal(words(name), want) {
			return true
		}
	}
	return false
}

// words splits a label into folded words with the punctuation around each word removed. Accents and compatibility forms fold the
// way Python's tokens does (NFKD, combining marks dropped): "Café" and "cafe", or a full-width "ＯＫ" and "ok", are the same words.
// A character the table has no fold for stays as it is, so a Greek or CJK word is still a word.
func words(label string) []string {
	var folded strings.Builder
	for _, r := range foldLabel(label) {
		if r < 128 {
			folded.WriteRune(r)
			continue
		}
		if f := compatibilityFold(r); f != " " {
			folded.WriteString(f) // "" for a combining mark
		} else {
			folded.WriteRune(r)
		}
	}
	var out []string
	for _, field := range strings.Fields(folded.String()) {
		word := strings.TrimFunc(field, func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsDigit(r) && r != '_' })
		if word != "" {
			out = append(out, word)
		}
	}
	return out
}
