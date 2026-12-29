package typing_test

import (
	"slices"
	"strings"
	"testing"

	"frostline/domain/typing"
)

func TestWhatBecameOfATextTheFieldDoesNotShowAsTyped(t *testing.T) {
	long := strings.Repeat("the quick brown fox jumps over the lazy dog ", 20)
	for _, c := range []struct { //nolint:govet // read order
		name, earlier, value, text string
		want                       typing.Kept
		gone                       []string
	}{
		{"a capital", "", "Hello world", "hello world", typing.Restyled, nil},
		{"all capitals", "", "HELLO WORLD", "hello world", typing.Restyled, nil},
		{"a curly apostrophe and a capital", "", "We don’t know ", "we don't know ", typing.Rewritten, nil},
		{"curly quotes, a long dash", "", "“so” — he said…", "\"so\" -- he said...", typing.Rewritten, nil},
		{"two spaces that end a sentence", "", "One. Two", "one  two", typing.Rewritten, nil},
		{"two spaces between numbers", "", "1. 2", "1  2", typing.Rewritten, nil},
		{"a mask", "", "(212) 555-0142", "2125550142", typing.Restyled, nil},
		{"a number typed with marks of its own", "", "(212) 555-0142", "212 555 0142", typing.Restyled, nil},
		{"one written together that the field splits", "", "+1 (212) 555-0142", "+1 2125550142", typing.Restyled, nil},
		{"behind what stood there", "Dear you, ", "Dear you, Hello", "hello", typing.Restyled, nil},
		{"a corrected word", "", "The weird address", "teh wierd adress", typing.Rewritten, nil},
		{"a shortcut written out", "", "On my way! home now", "omw home now", typing.Rewritten, nil},
		{"words that a field joins with a mark", "", "my_first-page", "My first page", typing.Rewritten, nil},
		{"one word made two", "", "A lot of it", "alot of it", typing.Rewritten, nil},

		{"every word after the second", "", "We don’t know", "we don't know what they will do ", typing.Missing, []string{"what", "they", "will", "do"}},
		{"one word in the middle", "", "I can’t even this sentence now", "i can't even type this sentence now", typing.Missing, []string{"type"}},
		{"the shortest word", "", "This is test", "this is a test", typing.Missing, []string{"a"}},
		{"a corrected word and a lost one", "", "The address", "teh wierd adress", typing.Missing, []string{"wierd"}},
		{"a word of words that a field joins", "", "my-page", "my first page", typing.Missing, nil},
		{"a letter, under a capital", "", "Helo world", "hello world", typing.Missing, nil},
		{"the last letters, under a curly apostrophe", "", "We don’t know wh", "we don't know what", typing.Missing, nil},
		{"a space", "", "Come into town", "come in to town", typing.Missing, []string{"to"}},
		{"the end of a text a field has no room for", "", "Eleven cha", "eleven char", typing.Missing, nil},
		{"behind what stood there", "Dear you, ", "Dear you, Hello", "hello there", typing.Missing, []string{"there"}},
		{"in front of what stood there", "Hello big wide world", "we know Hello big wide world", "we know what ", typing.Missing, []string{"what"}},
		{"in the middle of what stood there", "Dear you, bye", "Dear you, We don’t bye", "we don't know ", typing.Missing, []string{"know"}},
		{"in front of what it begins like", "the do", "the don't 5 the do", "don't 5 the a ", typing.Missing, []string{"a"}},
		{"in front of its own first word", "I'm do", "I'm don't do", "I'm don't ", typing.Missing, []string{"i'm"}},
		{"in front of a word that begins alike", "we know", "What we know", "what ", typing.Restyled, nil},
		{"between words that begin alike", "we we", "we WE'D we", "we'd ", typing.Restyled, nil},
		{"in the middle, only written otherwise", "one three", "one don’t three", "don't ", typing.Rewritten, nil},
		{"everything", "", "", "hello", typing.Missing, []string{"hello"}},
		{"a digit of a number", "", "(212) 555-014", "212 555 0142", typing.Missing, nil},
		{"another alphabet", "", "नमस्ते, कस्तो छ?", "नमस्ते, तपाईंलाई कस्तो छ?", typing.Missing, []string{"तपाईंलाई"}},
		{"a picture", "", "Ok see you", "ok \U0001F44D see you", typing.Missing, []string{"\U0001F44D"}},
		{"one word of 180", "", "T" + strings.Replace(long, "jumps ", "", 1)[1:], long, typing.Missing, []string{"jumps"}},
	} {
		got, gone := typing.Became(c.earlier, c.value, c.text)
		if got != c.want || c.gone != nil && !slices.Equal(gone, c.gone) || got != typing.Missing && gone != nil {
			t.Errorf("%s: %q for %q is %d, without %q; want %d, without %q", c.name, c.value, c.text, got, gone, c.want, c.gone)
		}
	}
}

// Whatever word is taken out of a sentence, and whatever the keyboard did to the looks of the rest, the answer is "missing".
func TestAWordTakenOutIsAlwaysMissed(t *testing.T) {
	for _, text := range []string{"we don't know what they will do", "i can't even type this sentence now", "a b c a b c", "is it is it is",
		"Grüße aus München, schöne Straße", "the the the the"} {
		words := strings.Fields(text)
		for i := range words {
			left := strings.Join(slices.Concat(words[:i], words[i+1:]), " ")
			for _, look := range []string{left, strings.ToUpper(left), strings.ReplaceAll(left, "'", "’") + " ", strings.ToUpper(left[:1]) + left[1:]} {
				if got, _ := typing.Became("", look, text); got != typing.Missing {
					t.Errorf("%q for %q is %d", look, text, got)
				}
			}
		}
	}
}

// The tree cuts a value at 240 characters, and one earlier where the cut would tear a picture.
func TestAValueOfTheTreesLengthMayBeCut(t *testing.T) {
	for _, c := range []struct {
		text       string
		whole, cut bool
	}{
		{strings.Repeat("a", 238), false, false}, {strings.Repeat("a", 239), false, true}, {strings.Repeat("a", 240), false, true},
		{strings.Repeat("a", 240), true, false}, {strings.Repeat("a", 237) + "\U0001F680", false, true},
		{strings.Repeat("•", 31), false, false}, {strings.Repeat("•", 32), false, true}, {strings.Repeat("•", 32), true, false},
	} {
		if got := (typing.Value{Text: c.text, Whole: c.whole}).Cut(); got != c.cut {
			t.Errorf("%d characters, read whole %v: cut %v", len([]rune(c.text)), c.whole, got)
		}
	}
}
