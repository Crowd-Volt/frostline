package review

import (
	"math"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf16"

	"frostline/codemode/runverbs"
)

// round is the nearest whole number, a half upward (JavaScript's Math.round): the boxes of two builds round the same way
// whichever side of zero they lie on.
func round(v float64) float64 { return math.Floor(v + 0.5) }

// tenth is v to a tenth.
func tenth(v float64) float64 { return round(v*10) / 10 }

// number is v in its shortest form: 8, 11.3.
func number(v float64) string {
	if v == 0 {
		return "0" // never -0
	}
	return strconv.FormatFloat(v, 'f', -1, 64)
}

// distance is the length of a way over several axes, summed so that the order of its parts does not matter.
func distance(parts ...float64) float64 {
	most := 0.0
	for _, v := range parts {
		most = max(most, math.Abs(v))
	}
	if most == 0 {
		return 0
	}
	sum, lost := 0.0, 0.0
	for _, v := range parts {
		n := math.Abs(v) / most
		add := n*n - lost
		next := sum + add
		lost = (next - sum) - add
		sum = next
	}
	return math.Sqrt(sum) * most
}

// length is how long a text is as a person's screen counts it, in UTF-16 units.
func length(text string) int {
	n := 0
	for _, r := range text {
		n += utf16.RuneLen(r)
	}
	return n
}

// cut is the first n units of a text.
func cut(text string, n int) string {
	units := utf16.Encode([]rune(text))
	if len(units) <= n {
		return text
	}
	if utf16.IsSurrogate(rune(units[n-1])) && units[n-1] < 0xDC00 { // half a character
		n--
	}
	return string(utf16.Decode(units[:n]))
}

// The spaces a label may hold: the plain ones, the no-break ones a clock is written with, and the rest of Unicode's.
const space = `[\s\v\p{Z}\x{feff}]`

//nolint:gochecknoglobals // constant patterns
var (
	spaces     = regexp.MustCompile(space + `+`)
	edgeSpaces = regexp.MustCompile(`^` + space + `+|` + space + `+$`)
	quotes     = regexp.MustCompile(`^["'“”‘’]+|["'“”‘’]+$`)
	camel      = regexp.MustCompile(`([a-z\d])([A-Z])`)
	parts      = regexp.MustCompile(`(?:[-_./]|` + space + `)+`)
	digits     = regexp.MustCompile(`^\d+$`)
	hexWord    = regexp.MustCompile(`(?i)^[0-9a-f]+$`)
	anyDigit   = regexp.MustCompile(`\d`)
	digitRuns  = regexp.MustCompile(`\d+`)
	sortWord   = regexp.MustCompile(space + `+(?:button|field|link|tab|icon|switch|image|picture|title|heading|text|label|row|card|sheet)$`)
)

func trim(text string) string { return edgeSpaces.ReplaceAllString(text, "") }

// start is the beginning of a long text, for a sentence that quotes it.
func start(text string) string { return clipped(text, 90) }

func clipped(text string, most int) string {
	if length(text) <= most {
		return text
	}
	return trim(cut(text, most-2)) + "…"
}

// split makes the words of an id: loginButton_2 is "login button". Numbers and long hashes are no words.
func split(id string) string {
	var out []string
	for _, w := range parts.Split(camel.ReplaceAllString(id, "$1 $2"), -1) {
		if w == "" || digits.MatchString(w) || len(w) >= 8 && hexWord.MatchString(w) && anyDigit.MatchString(w) {
			continue
		}
		out = append(out, w)
	}
	return strings.ToLower(strings.Join(out, " "))
}

// tidy is a name as it is compared: one form of each letter, no case, no quotes and single spaces.
func tidy(name string) string {
	return trim(quotes.ReplaceAllString(spaces.ReplaceAllString(trim(strings.ToLower(runverbs.NFKC(name))), " "), ""))
}

// covers is whether meant is one of names, or a phrase in one of them: "plants would like water" is in "13 plants would like water". A single
// word has to be the whole name, so nobody can cover a screen with one letter.
func covers(meant string, names []string) bool {
	m := tidy(meant)
	if m == "" {
		return false
	}
	short := sortWord.ReplaceAllString(m, "")
	for _, name := range names {
		n := tidy(name)
		if n == m || short != m && length(short) > 1 && n == short || phrase(m) && strings.Contains(onlyWords(n), onlyWords(m)) {
			return true
		}
	}
	return false
}

// onlyWords is a name without its commas and full stops, and a space around each word.
func onlyWords(name string) string {
	return " " + strings.Join(strings.FieldsFunc(name, func(r rune) bool { return r == ' ' || strings.ContainsRune(".,:;!?…()", r) }), " ") + " "
}

// phrase is whether a name is long enough to mean one thing wherever it stands: two words or more, ten letters or more.
func phrase(name string) bool { return strings.Contains(name, " ") && length(name) >= 10 }
