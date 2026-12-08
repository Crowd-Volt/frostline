package typing

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/domain/observe"
)

// State is what the field the text went into shows.
type State uint8

// The states: no field changed; the field holds the text; it holds fewer or more characters than were typed; or others.
const (
	NoField State = iota
	Arrived
	Short
	Long
	Differs
)

// String is the state's Python name.
func (s State) String() string {
	switch s {
	case Arrived:
		return "ok"
	case Short:
		return "short"
	case Long:
		return "long"
	case Differs:
		return "differs"
	case NoField:
	}
	return ""
}

// How a field was compared.
const (
	ByContent   = "content"
	ByHash      = "hash"
	ByLength    = "length"
	ByInsertion = "insertion"
	ByFormat    = "formatted"
)

// Verdict is the field the text went into and what it shows. Count is the number of characters that arrived, for a field
// that does not hold the text. How is empty for a secure field judged short or long by its length.
type Verdict struct {
	How   string
	Field Field
	State State
	Count int
}

func runes(text string) int { return utf8.RuneCountInString(text) }

// hashLimit is the longest text a secure field is judged by hash for.
const hashLimit = 32

// Judge finds the field the text went into, comparing the reads before and after typing it. key is the check's own hash key
// (empty: secure fields are judged by length).
func Judge(before, after *Values, text, key string) Verdict {
	var changed []Field
	for _, field := range after.Fields() {
		if after.Text(field) != before.Text(field) {
			changed = append(changed, field)
		}
	}
	// The native text input focused before typing is the only native input the keys went to: a changed other one (an input
	// that appeared holding the text, one the app moved focus to) is not judged. Without it, a native text input is judged
	// before any other native node whose value changed with it (a scroll indicator's "0%" that came with a results list).
	// Hosted and web fields, which the app's focus does not name, stay.
	typed, known := before.Focused()
	for _, keep := range []func(Field) bool{func(f Field) bool { return known && f == typed },
		func(f Field) bool { return !known && f.Input }} {
		if known || slices.ContainsFunc(changed, keep) {
			changed = slices.DeleteFunc(changed, func(f Field) bool {
				value, _ := after.Get(f)
				return !keep(f) && !f.Hosted && !value.Web
			})
			break
		}
	}
	// A secure field re-entered with a text as long as the old one shows as many bullets as before (iOS clears it on the first
	// key): its keyed hash says whether it holds the text.
	// A field that already held the text (the same hash before typing) is not proof: the keys may not have landed yet.
	if value, seen := after.Get(typed); known && seen && key != "" && value.Hash != "" && IsSecure(value.Text) &&
		runes(text) <= hashLimit && value.Hash == ValueHash(key, text) {
		if held, _ := before.Get(typed); held.Hash != value.Hash {
			return Verdict{Field: typed, State: Arrived, How: ByHash}
		}
	}
	// Exact plaintext is stronger evidence than an unrelated secure field's changed bullet count.
	for _, field := range changed {
		if v := after.Text(field); v == text || v == before.Text(field)+text {
			return Verdict{Field: field, State: Arrived, How: ByContent}
		}
	}
	// A field read twice (a web view's DOM node and its accessibility twin) is judged by the read that has the hash.
	slices.SortStableFunc(changed, func(a, b Field) int {
		return hashRank(after, a) - hashRank(after, b)
	})
	for _, field := range changed {
		b := before.Text(field)
		value, _ := after.Get(field)
		v := value.Text
		if IsSecure(v) {
			base := 0 // an empty secure field shows its placeholder as its value
			if IsSecure(b) {
				base = runes(b)
			}
			n := runes(v) - base
			state := Differs
			switch {
			case n < runes(text):
				state = Short
			case n > runes(text):
				state = Long
			}
			if key != "" && base == 0 && value.Hash != "" && runes(text) <= hashLimit {
				// The whole text is what was typed: compare it, not only its length (a login was rejected with the right number
				// of bullets).
				if value.Hash == ValueHash(key, text) {
					return Verdict{Field: field, State: Arrived, How: ByHash}
				}
				return Verdict{Field: field, State: state, Count: n, How: ByHash}
			}
			if n == runes(text) {
				return Verdict{Field: field, State: Arrived, How: ByLength}
			}
			return Verdict{Field: field, State: state, Count: n, How: ByLength}
		}
		if v == text || v == b+text {
			return Verdict{Field: field, State: Arrived, How: ByContent}
		}
		if b != "" && runes(v) == runes(b)+runes(text) && Inserted(b, v, text) { // the caret was inside the text
			return Verdict{Field: field, State: Arrived, How: ByInsertion}
		}
	}
	if len(changed) != 0 { // a plain field that changed but does not hold the text
		field := changed[0]
		b, v := before.Text(field), after.Text(field)
		typed := runes(v)
		if strings.HasPrefix(v, b) {
			typed -= runes(b)
		}
		return Verdict{Field: field, State: Differs, Count: max(typed, 0), How: ByContent}
	}
	return Verdict{}
}

func hashRank(values *Values, field Field) int {
	if value, _ := values.Get(field); value.Hash != "" {
		return 0
	}
	return 1
}

// Inserted reports whether value is the field's earlier text with all of text at one place, over nothing (a caret) or over a
// selection.
func Inserted(earlier, value, text string) bool {
	v, n := []rune(value), runes(text)
	if len(v) > runes(earlier)+n {
		return false
	}
	for p := 0; p+n <= len(v); p++ {
		if string(v[p:p+n]) == text && strings.HasPrefix(earlier, string(v[:p])) && strings.HasSuffix(earlier, string(v[p+n:])) {
			return true
		}
	}
	return false
}

// OwnChars is how many of value's last characters are certainly new since the field held earlier: all a retype may delete.
// seen says the read before typing saw the field. ok is false when that is not proved: the field holds text value does not
// start with (a caret inside the text, a replaced selection), it was secure, or it was not seen before.
func OwnChars(earlier string, seen bool, value string) (count int, ok bool) {
	switch {
	case !seen:
		return 0, false
	case earlier == "":
		return runes(value), true
	case !IsSecure(earlier) && strings.HasPrefix(value, earlier):
		return runes(value) - runes(earlier), true
	}
	return 0, false
}

// formatChars are the characters a formatting field adds. Only an observed one enables the relaxed comparison, and only for
// typed letters and digits, so typed punctuation is never ignored.
const formatChars = " ()-+./"

func isAlnumRune(r rune) bool { return unicode.IsLetter(r) || unicode.IsNumber(r) }

// isAlnum is str.isalnum: at least one character, all of them letters or digits.
func isAlnum(text string) bool {
	return text != "" && strings.IndexFunc(text, func(r rune) bool { return !isAlnumRune(r) }) < 0
}

// alnum is the letters and digits of a text, case-folded.
func alnum(text string) string {
	return strings.Map(func(r rune) rune {
		if isAlnumRune(r) {
			return r
		}
		return -1
	}, casefold(text))
}

// casefold is str.casefold for what typing compares: the full folding observe keeps, without its quote and space rules.
func casefold(text string) string {
	var out strings.Builder
	for _, r := range text {
		out.WriteString(observe.FoldRune(r))
	}
	return out.String()
}

func subsequence(a, b string) bool {
	rest := []rune(a)
	for _, r := range b {
		if len(rest) != 0 && rest[0] == r {
			rest = rest[1:]
		}
	}
	return len(rest) == 0
}

// formatVerdict compares the letters and digits of a formatted value with the typed ones: "same", "lost", "wrong", or ""
// when the value is not a formatted one.
func formatVerdict(got, text string) string {
	if !isAlnum(text) || !strings.ContainsAny(got, formatChars) {
		return ""
	}
	if strings.IndexFunc(got, func(r rune) bool { return !isAlnumRune(r) && !strings.ContainsRune(formatChars, r) }) >= 0 {
		return ""
	}
	g, t := alnum(got), alnum(text)
	switch {
	case g == t:
		return "same"
	case g != "" && runes(g) < runes(t) && subsequence(g, t):
		return "lost"
	}
	return "wrong"
}

var (
	phone7  = regexp.MustCompile(`^[0-9]{3}[- ][0-9]{0,4}$`)
	phone10 = regexp.MustCompile(`^(?:\([0-9]{1,3}|\([0-9]{3}\) ?[0-9]{0,3}(?:-[0-9]{0,4})?|` +
		`[0-9]{3}-[0-9]{0,3}(?:-[0-9]{0,4})?|[0-9]{3} [0-9]{0,3}(?: [0-9]{0,4})?)$`)
)

// phoneMask recognizes a complete or partial North American phone mask in digit-only input.
func phoneMask(got, text string) bool {
	if text == "" || strings.Trim(text, "0123456789") != "" {
		return false
	}
	switch len(text) {
	case 7:
		return phone7.MatchString(got)
	case 10:
		return phone10.MatchString(got)
	}
	return false
}

// accented reports a letter with a diacritic the typed text did not have: the press-and-hold popover's pick.
func accented(value, text string) bool {
	return strings.IndexFunc(value, func(r rune) bool { return unicode.Is(decomposable, r) && !strings.ContainsRune(text, r) }) >= 0
}

// KeyLoss reports whether the field looks like keys were dropped or doubled (retype) rather than text the app changed (keep).
// Dropped: what arrived is a shorter subsequence of the typed text. Doubled: the typed text is a subsequence of a longer
// arrival. An accent the text did not have is the press-and-hold popover's pick (it also eats the next key). What arrived
// being made only of typed characters, yet not the text, is dropped and doubled keys together ("mmisisippi"); text an app
// changes on purpose (smart dashes, capitals, formatting) holds a character that was not typed.
func KeyLoss(earlier, value, text string) bool {
	got := value
	if earlier != "" && strings.HasPrefix(value, earlier) {
		got = value[len(earlier):]
	}
	if accented(got, text) {
		return true
	}
	// A field that formats what it is given (a phone number) adds characters that were not typed.
	verdict := formatVerdict(got, text)
	if verdict == "same" {
		return false
	}
	// A mismatch needs independent formatting evidence. Punctuation alone can be native autocorrect.
	if verdict != "" && phoneMask(got, text) {
		return true
	}
	if runes(got) < runes(text) && subsequence(got, text) || runes(got) > runes(text) && subsequence(text, got) {
		return true
	}
	return got != "" && got != text && strings.IndexFunc(got, func(r rune) bool { return !strings.ContainsRune(text, r) }) < 0
}

// FormattedMatch reports whether a secret typed into a plain formatting field shows all of it, by the formatting rule
// ("2025550101" shown as "(202) 555-0101"). Only the verdict leaves the caller.
func FormattedMatch(earlier, value, text string) bool {
	got := value
	if earlier != "" && strings.HasPrefix(value, earlier) {
		got = value[len(earlier):]
	}
	return formatVerdict(got, text) == "same"
}
