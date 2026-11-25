package codemode

import (
	"errors"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Search limits, as the MCP search tool and search() in a script advertise them.
const (
	DefaultSearchLimit = 20
	MaxSearchLimit     = 50
	maxQueryRunes      = 120
	hugeInteger        = 1 << 40 // larger than any page arithmetic needs, small enough not to overflow it
)

// SearchPage is one page of search results.
type SearchPage struct {
	Next      *int    `json:"next"`
	Items     []Entry `json:"items"`
	Remaining int     `json:"remaining"`
}

// SearchError is a refused search argument. Its text is shown to the caller.
type SearchError struct{ message string }

func (e *SearchError) Error() string { return e.message }

func searchError(message string) error { return &SearchError{message: message} }

var errSearchShape = searchError("search takes a query string or query, namespace, limit and offset options")

// Search finds documented methods whose path, description and group contain every query word.
// args is the JSON a script or the MCP tool sent: a string, or an object of query, namespace, limit and offset.
func (s *Surface) Search(args []byte) (SearchPage, error) {
	if len(args) == 0 {
		args = []byte("{}")
	}
	options, err := decodeWith(args, lastDuplicateWins)
	if err != nil {
		return SearchPage{}, errSearchShape
	}
	if options.kind == kindString {
		options = &value{kind: kindObject, members: []member{{key: "query", value: options}}}
	}
	if options.kind != kindObject {
		return SearchPage{}, errSearchShape
	}
	for _, m := range options.members {
		switch m.key {
		case "query", "namespace", "limit", "offset":
		default:
			return SearchPage{}, errSearchShape
		}
	}
	query := ""
	if raw, given := options.lookup("query"); given {
		if raw.kind != kindString || utf8.RuneCountInString(raw.str) > maxQueryRunes {
			return SearchPage{}, searchError("query must be a string up to 120 characters")
		}
		query = raw.str
	}
	namespace := ""
	if raw, given := options.lookup("namespace"); given {
		if raw.kind != kindString || !s.catalog.get("namespaces").has(raw.str) {
			return SearchPage{}, searchError("namespace must be " + strings.Join(s.Namespaces(), ", "))
		}
		namespace = raw.str
	}
	limit, ok := integer(options, "limit", DefaultSearchLimit)
	if !ok || limit < 1 || limit > MaxSearchLimit {
		return SearchPage{}, searchError("limit must be an integer from 1 to " + strconv.Itoa(MaxSearchLimit))
	}
	offset, ok := integer(options, "offset", 0)
	if !ok || offset < 0 {
		return SearchPage{}, searchError("offset must be a non-negative integer")
	}
	return s.search(query, namespace, limit, offset), nil
}

func (s *Surface) search(query, namespace string, limit, offset int) SearchPage {
	tokens := pythonFields(casefold(query))
	found := []Entry{}
	for _, entry := range s.Entries() {
		if namespace != "" && !strings.HasPrefix(entry.Path, "d."+namespace+".") {
			continue
		}
		words := casefold(entry.Path + " " + entry.Description + " " + entry.Group)
		matched := true
		for _, token := range tokens {
			if !strings.Contains(words, token) {
				matched = false
				break
			}
		}
		if matched {
			found = append(found, entry)
		}
	}
	end := offset + limit
	page := SearchPage{Items: found[min(offset, len(found)):min(end, len(found))], Remaining: max(0, len(found)-end)}
	if page.Remaining > 0 {
		page.Next = &end
	}
	return page
}

var errNotInteger = errors.New("not an integer")

// integer reads a JSON integer member (Python's type(x) is int: no fraction, exponent or boolean); absent gives fallback.
func integer(options *value, key string, fallback int) (int, bool) {
	v, given := options.lookup(key)
	if !given {
		return fallback, true
	}
	n, err := parseInteger(v)
	return n, err == nil
}

func parseInteger(v *value) (int, error) {
	if v.kind != kindNumber || strings.ContainsAny(v.str, ".eE") {
		return 0, errNotInteger
	}
	n, err := strconv.Atoi(v.str)
	if errors.Is(err, strconv.ErrRange) {
		// Python's ints have no range: an out-of-range value is only too large or too small.
		if strings.HasPrefix(v.str, "-") {
			return -hugeInteger, nil
		}
		return hugeInteger, nil
	}
	if err != nil {
		return 0, errNotInteger
	}
	return max(-hugeInteger, min(n, hugeInteger)), nil
}

// PythonJSON renders the page as Python's json.dumps renders CODE.search's dict: keys items, remaining, next, and each
// item's path, description, signature, group. compact selects separators (",", ":"); asciiOnly is ensure_ascii.
func (p SearchPage) PythonJSON(compact, asciiOnly bool) string {
	items := &value{kind: kindArray}
	for _, entry := range p.Items {
		item := &value{kind: kindObject, members: []member{
			{key: "path", value: &value{kind: kindString, str: entry.Path}},
			{key: "description", value: &value{kind: kindString, str: entry.Description}},
			{key: "signature", value: &value{kind: kindString, str: entry.Signature}},
		}}
		if entry.Group != "" {
			item.members = append(item.members, member{key: "group", value: &value{kind: kindString, str: entry.Group}})
		}
		items.items = append(items.items, item)
	}
	next := &value{kind: kindNull}
	if p.Next != nil {
		next = &value{kind: kindNumber, str: strconv.Itoa(*p.Next)}
	}
	page := &value{kind: kindObject, members: []member{
		{key: "items", value: items},
		{key: "remaining", value: &value{kind: kindNumber, str: strconv.Itoa(p.Remaining)}},
		{key: "next", value: next},
	}}
	if compact {
		return page.pythonCompact(asciiOnly)
	}
	return page.pythonJSON(asciiOnly)
}

// fullFolds are the CaseFolding.txt full (F) mappings Python's str.casefold applies beyond lower-casing, for the
// letters a search query can plausibly hold (Latin ligatures and sharp s).
var fullFolds = map[rune]string{
	'ß': "ss", 'ẞ': "ss", 'ﬀ': "ff", 'ﬁ': "fi", 'ﬂ': "fl", 'ﬃ': "ffi", 'ﬄ': "ffl", 'ﬅ': "st", 'ﬆ': "st",
	'İ': "i\u0307", 'ŉ': "\u02bcn", 'ǰ': "j\u030c",
}

// casefold approximates Python's str.casefold: full folds for the letters above, simple lower-casing otherwise.
func casefold(text string) string {
	var out strings.Builder
	for _, r := range text {
		if folded, ok := fullFolds[r]; ok {
			out.WriteString(folded)
			continue
		}
		out.WriteRune(unicode.ToLower(r))
	}
	return out.String()
}

// pythonFields splits on the characters Python's str.split() treats as whitespace: Go's unicode.IsSpace plus the
// information separators U+001C to U+001F.
func pythonFields(text string) []string {
	return strings.FieldsFunc(text, func(r rune) bool { return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f) })
}
