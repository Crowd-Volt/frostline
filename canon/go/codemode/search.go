package codemode

import (
	"cmp"
	"errors"
	"slices"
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
	briefBytes         = 2600    // what the answer of a search may hold before the methods behind the best one are cut to a line
	briefRunes         = 140     // that line
	hugeInteger        = 1 << 40 // larger than any page arithmetic needs, small enough not to overflow it
)

// SearchPage is one page of search results.
type SearchPage struct {
	Next      *int    `json:"next"`
	Note      string  `json:"note,omitempty"` // of a brief page: how to read a method whole
	Items     []Entry `json:"items"`
	Remaining int     `json:"remaining"`
	first     bool    // the best match of a query stands first
	verbose   bool    // the caller asked for every method whole
}

// Brief is the page as a caller reads it without a word more: the best match whole, and as many of the others as fit briefBytes; the rest
// by name and first sentence. A search for "rn" gave 22,000 characters, a dozen whole descriptions, for one that was asked for. In a script
// an item keeps its signature, which a script may read. verbose: true leaves the page as it is.
func (p SearchPage) Brief(script bool) SearchPage {
	if p.verbose {
		return p
	}
	cut := make([]Entry, len(p.Items))
	size := 0
	for i, entry := range p.Items {
		cut[i] = Entry{Path: entry.Path, Description: firstSentence(entry.Description), Group: entry.Group}
		if script {
			cut[i].Signature, cut[i].Types = entry.Signature, entry.Types
		}
		size += cut[i].size()
	}
	short := 0
	for i, entry := range p.Items {
		grown := size - cut[i].size() + entry.size()
		if grown <= briefBytes || i == 0 && p.first {
			cut[i], size = entry, grown
			continue
		}
		if cut[i] != entry {
			short++
		}
	}
	p.Items = cut
	if short > 0 {
		p.Note = "search one name for its whole text, or pass verbose: true"
	}
	return p
}

func (e *Entry) size() int {
	return len(e.Path) + len(e.Description) + len(e.Signature) + len(e.Types) + len(e.Group) + len(`{"path":"","description":""},`)
}

// firstSentence is the start of a method's documentation, one line of at most briefRunes.
func firstSentence(text string) string {
	text, _, _ = strings.Cut(text, "\n")
	for i := range len(text) {
		if (text[i] == '.' || text[i] == ':') && (i+1 == len(text) || text[i+1] == ' ') {
			text = text[:i+1]
			break
		}
	}
	if runes := []rune(text); len(runes) > briefRunes {
		text = string(runes[:briefRunes-3]) + "..."
	}
	return text
}

// SearchError is a refused search argument. Its text is shown to the caller.
type SearchError struct{ message string }

func (e *SearchError) Error() string { return e.message }

func searchError(message string) error { return &SearchError{message: message} }

var errSearchShape = searchError("search takes a query string or query, namespace, limit, offset and verbose options")

// Search finds documented methods by their names, other names (keywords), declared types and documentation.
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
		case "query", "namespace", "limit", "offset", "verbose":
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
	verbose := false
	if raw, given := options.lookup("verbose"); given {
		if raw.kind != kindBool {
			return SearchPage{}, searchError("verbose must be true or false")
		}
		verbose = raw.boolean
	}
	page := s.search(query, namespace, limit, offset)
	page.verbose, page.first = verbose, offset == 0 && strings.TrimSpace(query) != ""
	return page, nil
}

func (s *Surface) search(query, namespace string, limit, offset int) SearchPage {
	found := s.ranked(queryTerms(query), namespace)
	end := offset + limit
	page := SearchPage{Items: found[min(offset, len(found)):min(end, len(found))], Remaining: max(0, len(found)-end)}
	if page.Remaining > 0 {
		page.Next = &end
	}
	return page
}

// ranked returns the methods that match every term, best first (catalog order between equals). When no method matches them
// all, it returns the methods that match some term as a whole word, the ones matching the most terms first.
func (s *Surface) ranked(terms []string, namespace string) []Entry {
	type hit struct {
		entry          Entry
		matched, score int
		whole          bool
	}
	type candidate struct {
		entry    Entry
		keywords string
	}
	var pool []candidate
	for _, m := range s.documented() {
		if namespace == "" || strings.HasPrefix(m.key, namespace+".") {
			pool = append(pool, candidate{entryOf(m), m.value.text("keywords")})
		}
	}
	if namespace == "" {
		for _, helper := range s.helperSearchEntries() {
			pool = append(pool, candidate{helper.Entry, helper.keywords})
		}
		for _, tool := range s.machineSearchEntries() {
			pool = append(pool, candidate{tool.Entry, tool.keywords})
		}
	}
	var all, some []hit
	for _, c := range pool {
		found := hit{entry: c.entry}
		doc := documentOf(&found.entry, c.keywords)
		for _, term := range terms {
			points, whole := doc.score(term)
			if points == 0 {
				continue
			}
			found.matched++
			found.score += points
			found.whole = found.whole || whole
		}
		found.entry.Types = s.namedTypes(&found.entry, terms)
		switch {
		case found.matched == len(terms):
			all = append(all, found)
		case found.whole:
			some = append(some, found)
		}
	}
	if len(all) == 0 {
		all = some
	}
	slices.SortStableFunc(all, func(a, b hit) int {
		return cmp.Or(cmp.Compare(b.matched, a.matched), cmp.Compare(b.score, a.score))
	})
	result := make([]Entry, 0, len(all))
	for i := range all {
		result = append(result, all[i].entry)
	}
	return result
}

// helperSearchEntries lists the members of fl and review (fl.each, review.flow, ...) as search shows them: each one's declaration
// and its documentation comment from the reducers' declaration, and the catalog's keywords for it.
func (s *Surface) helperSearchEntries() []machineEntry {
	keywords := s.catalog.get("helper_keywords")
	var entries []machineEntry
	doc, owner, inside := "", "", false
	for _, line := range s.contract.strings("reducers") {
		trimmed := strings.TrimSpace(line)
		switch {
		case line == helpersOpen, line == reviewOpen:
			owner, inside = "fl.", true
			if line == reviewOpen {
				owner = "review."
			}
		case !inside:
		case strings.HasPrefix(line, "}"):
			inside = false
		case strings.HasPrefix(trimmed, "/**") && strings.HasSuffix(trimmed, "*/"):
			doc = strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(trimmed, "/**"), "*/"))
		default:
			if match := helperMember.FindStringSubmatch(line); match != nil {
				entries = append(entries, machineEntry{Entry{
					Path: owner + match[1], Description: doc, Signature: owner + strings.TrimSuffix(trimmed, ";"),
				}, keywords.text(match[1])})
			}
			doc = ""
		}
	}
	return entries
}

func documentOf(entry *Entry, keywords string) document {
	name := strings.TrimPrefix(strings.TrimPrefix(entry.Path, "d."), "fl.")
	text := entry.Path + " " + entry.Description + " " + entry.Group
	return document{
		name: words(name), keywords: words(keywords), types: words(entry.Signature), doc: words(entry.Description + " " + entry.Group),
		text:    casefold(text + " " + keywords + " " + entry.Signature),
		compact: squash(name) + " " + squash(keywords),
	}
}

// namedTypes declares the catalog types the query names and the method's declaration uses, so a search for "TapTarget" shows
// what it is.
func (s *Surface) namedTypes(entry *Entry, terms []string) string {
	var lines []string
	used := words(entry.Signature)
	for _, m := range s.catalog.get("types").members {
		folded := casefold(m.key)
		if used[folded] && slices.ContainsFunc(terms, func(term string) bool { return casefold(term) == folded }) {
			lines = append(lines, "type "+m.key+" = "+typescript(m.value)+";")
		}
	}
	if s.devices != nil && used[casefold(deviceNameType)] {
		lines = append(lines, DeviceNameDeclaration(s.devices))
	}
	return strings.Join(lines, "\n")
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
		}}
		if entry.Signature != "" {
			item.members = append(item.members, member{key: "signature", value: &value{kind: kindString, str: entry.Signature}})
		}
		if entry.Group != "" {
			item.members = append(item.members, member{key: "group", value: &value{kind: kindString, str: entry.Group}})
		}
		if entry.Types != "" {
			item.members = append(item.members, member{key: "types", value: &value{kind: kindString, str: entry.Types}})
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
	if p.Note != "" {
		page.members = append(page.members, member{key: "note", value: &value{kind: kindString, str: p.Note}})
	}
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
