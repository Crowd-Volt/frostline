package argparse

import "frostline/schema"

// Mistyped reports a word that is no verb but is close to one, or is a verb's former name: the parser's refusal of it says
// which was meant. The name of an extension on a box is neither.
func Mistyped(catalog *schema.Catalog, word string) bool {
	if catalog.Owns(word) {
		return false
	}
	verbs := (&parser{catalog: catalog}).publicVerbs()
	return catalog.Root.VerbHints[word] != "" || NamesRN(word) || len(closest(word, append(verbs, catalog.Root.ExtraVerbs...), 3)) > 0
}
