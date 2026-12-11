package redact

import (
	"bytes"
	"cmp"
	"regexp"
	"slices"
	"strings"
	"unicode"
)

// The two lines of a private key, PEM's and PGP's.
const (
	pemBeginShape = `-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY(?: BLOCK)?-----`
	pemEndShape   = `-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY(?: BLOCK)?-----`
)

// keyTextMax is the longest line taken for a line of a key: PEM wraps at 64 or 76, a key written unwrapped is a few KiB.
const keyTextMax = 8 << 10

var (
	pemBegin = regexp.MustCompile(pemBeginShape)
	pemEnd   = regexp.MustCompile(pemEndShape)
	// pemBody is a line that looks like a key's by itself: a long run of base64, a header, or nothing.
	pemBody  = regexp.MustCompile(`^[` + uniSpace + `]*(?:[A-Za-z0-9+/=]{16,}|Proc-Type:.*|DEK-Info:.*)?[` + uniSpace + `]*$`)
	pemSpace = regexp.MustCompile(`^[` + uniSpace + `]+|[` + uniSpace + `]+$`)
)

// PEMEdges says what a line does to a private key block: closes says it holds the END line of a block that began before it, opens
// that it holds a BEGIN line with no END after it. A key that is whole on one line does neither (the scrubber hides it).
func PEMEdges(line string) (opens, closes bool) {
	if !strings.Contains(line, "PRIVATE KEY") {
		return false, false
	}
	begins, ends := pemBegin.FindAllStringIndex(line, -1), pemEnd.FindAllStringIndex(line, -1)
	switch {
	case len(begins) == 0:
		return false, len(ends) != 0
	case len(ends) == 0:
		return true, false
	}
	return begins[len(begins)-1][0] > ends[len(ends)-1][0], ends[0][0] < begins[0][0]
}

// keyHeaders are the header lines of a PEM or PGP key.
var keyHeaders = []string{"Proc-Type:", "DEK-Info:", "Version:", "Comment:", "Charset:", "Hash:", "MessageID:"}

// KeyText says whether line may stand between a key's two lines, where a BEGIN or END line says it is a key's: base64 of any length
// (a key's last line is often short, as is PGP's checksum), a header, nothing, or what a scrubber made of one of those. It is asked
// for every line a read walks, so it is written by hand.
func KeyText(line string) bool {
	if len(line) > keyTextMax {
		return false
	}
	if strings.Contains(line, Redacted) {
		line = strings.ReplaceAll(line, Redacted, "")
	}
	line = strings.TrimFunc(line, isUniSpace)
	for i := 0; i < len(line); i++ {
		if c := line[i]; !isAlnum(c) && c != '+' && c != '/' && c != '=' {
			return slices.ContainsFunc(keyHeaders, func(h string) bool { return strings.HasPrefix(line, h) }) && !strings.Contains(line, "\n")
		}
	}
	return true
}

// isUniSpace is uniSpace, rune by rune.
func isUniSpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

// KeyBlocks follows private key blocks through the lines of a log read from its start, one at a time. It is given the lines as they
// were written: a scrubber may rewrite a BEGIN line (secret: -----BEGIN ...) so that nothing reads it as one.
type KeyBlocks struct {
	// Passes says a line is another writer's and no part of a block it stands in: it is kept, and the block goes on.
	Passes func(string) bool
	// Inside says the next line stands in a block.
	Inside bool
	// unfinished says a BEGIN was seen with no END after it yet: another writer's line may have ended the block here, so what still
	// looks like key text by itself stays hidden until the END.
	unfinished bool
}

// KeyStep is what one line is to the key blocks of a log.
type KeyStep struct {
	// Show says the line is no part of a key: it is shown.
	Show bool
	// Dangling says the line ends a block whose BEGIN was never seen: the key text shown just before it is the key's.
	Dangling bool
	// Blocks is how many <redacted> lines stand here, one for each block the line begins (or ends, for a dangling one).
	Blocks int
}

// Step takes the next line.
func (k *KeyBlocks) Step(line string) KeyStep {
	opens, closes := PEMEdges(line)
	var step KeyStep
	if closes {
		if !k.Inside {
			step.Dangling = true
			step.Blocks++
		}
		k.Inside, k.unfinished = false, false
	}
	if opens {
		k.Inside, k.unfinished = true, true
		step.Blocks++
	}
	if opens || closes {
		return step
	}
	if k.Inside {
		switch {
		case KeyText(line):
			return step
		case k.Passes != nil && k.Passes(line):
			step.Show = true
			return step
		}
		k.Inside = false
	}
	step.Show = !k.unfinished || !LooksLikeKey(line)
	return step
}

// LooksLikeKey says a line is, by itself, what a line of a key looks like: not blank, and a long run of base64 or a header.
func LooksLikeKey(line string) bool { return trimmed(line) != "" && pemBody.MatchString(line) }

// Collapse turns each private key block in lines, which a scrubber sees one at a time, into one <redacted> line.
type Collapse struct {
	// Passes is KeyBlocks.Passes.
	Passes func(string) bool
	// Loose says a BEGIN was seen that is not in lines (a grep left it out): every line that looks like key text goes.
	Loose bool
	// Open says the first line stands inside a block whose BEGIN line is before lines.
	Open bool
	// Unfinished says a BEGIN with no END is before lines, with another writer's line since.
	Unfinished bool
}

// Lines is lines, as they were written, with their key blocks collapsed. A BEGIN with no END (still being written) hides the key
// text after it; an END with no BEGIN (cut off by the window) hides the key text before it.
func (c Collapse) Lines(lines []string) []string {
	out := make([]string, 0, len(lines))
	blocks := KeyBlocks{Passes: c.Passes, unfinished: c.Unfinished}
	if c.Open && len(lines) != 0 {
		blocks.Inside, blocks.unfinished = true, true
		out = append(out, Redacted)
	}
	for _, line := range lines {
		step := blocks.Step(line)
		if step.Dangling {
			for len(out) != 0 && out[len(out)-1] != Redacted && KeyText(out[len(out)-1]) {
				out = out[:len(out)-1]
			}
		}
		for range step.Blocks {
			out = append(out, Redacted)
		}
		if step.Show && (!c.Loose || !LooksLikeKey(line)) {
			out = append(out, line)
		}
	}
	return out
}

// CollapsePEM is Collapse over lines that begin outside a block.
func CollapsePEM(lines []string, loose bool) []string { return Collapse{Loose: loose}.Lines(lines) }

func trimmed(s string) string { return pemSpace.ReplaceAllString(s, "") }

// What pemKeys reads: main's linear shape (tokenShapes' slot until now: its body stops at the next marker) and the line an old-shape
// marker's words end with.
var (
	pemStrict = regexp.MustCompile(`-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----(?:-{0,4}[^-])*?-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----`)
	pemKey    = []byte("PRIVATE KEY-----")
	// cookieName says the cookie pass may match (Go's (?i) folds the Kelvin sign too).
	cookieName = regexp.MustCompile(`(?i)cookie`)
)

// pemKeys is Python's pem_keys: it hides every private key one of the PEM shapes before hid, never less than any of them, and every
// cookie value and PGP block the passes after them hid. The orders before: main Python (the linear shape, then cookies), Python before
// SEC-2514 (the old shape: words any of [A-Z0-9 _-], body anything, then cookies) and main Go (the linear shape, cookies, folded
// cookies, the old shape over what they left (wideKey), then pgpBlock). A key span may run over a "Cookie:" name or a PGP BEGIN line,
// and a <redacted> may join a cookie's line to the next, so the passes after, which still run, would not meet what they met in those
// orders: their spans in each order's text join the union too. The old shape is walked: a marker's words end with
// its run of [A-Z0-9 _-], a search over the ends of PRIVATE KEY----- gives the longest, another over the END markers the first END
// after them. A few integers per marker, whatever the input.
func pemKeys(data []byte) []byte {
	strict := make([][2]int, 0, 4)
	for _, m := range pemStrict.FindAllIndex(data, -1) {
		strict = append(strict, [2]int{m[0], m[1]})
	}
	keys := make([]int, 0, bytes.Count(data, pemKey)) // sized once: append grows a long slice by a quarter at a time
	for at := 0; ; {
		i := bytes.Index(data[at:], pemKey)
		if i < 0 {
			break
		}
		at += i + len(pemKey)
		keys = append(keys, at)
	}
	old := pemWalk(data, keys, nil)
	parts, cut := [][][2]int{strict, old}, strict
	var mainCookies [][]cookieFound // main Go's cookie passes: dropRests took their long lines' rests once every pass had run
	if cookieName.Match(data) {
		ascii := cookiesAfter(data, strict, cookieHead)
		parts = append(parts, cookieHidden(data, cookiesAfter(data, old, cookieHead), old))
		mainCookies, cut = append(mainCookies, ascii), spanUnion(strict, cookieRead(ascii))
		if bytes.Contains(data, []byte("\u212a")) { // main Go's folded pass met what the cookie slot left
			folded := cookiesAfter(data, cut, foldedCookieHead)
			mainCookies, cut = append(mainCookies, folded), spanUnion(cut, cookieRead(folded))
		}
	}
	wide := pemWalk(data, keys, cut)
	parts = append(parts, wide)
	// main Go's text once every pass had run
	last := spanUnion(cut, wide)
	if bytes.Contains(data, []byte("PRIVATE KEY BLOCK-----")) { // main Go's pgpBlock met what wideKey left
		text, back := textAfter(data, last)
		found := pgpBlock.FindAllIndex(text, -1)
		pgp := make([][2]int, len(found))
		for i, m := range found {
			pgp[i] = [2]int{back(m[0], false), back(m[1], true)}
		}
		parts, last = append(parts, pgp), spanUnion(last, pgp)
	}
	for _, found := range mainCookies { // a key a later pass hid may join a long cookie's line to the next
		parts = append(parts, cookieHidden(data, found, last))
	}
	total := 0
	for _, part := range parts {
		total += len(part)
	}
	spans := make([][2]int, 0, total) // sized once, as keys
	for _, part := range parts {
		spans = append(spans, part...)
	}
	if len(spans) == 0 {
		return data
	}
	slices.SortFunc(spans, func(a, b [2]int) int { return cmp.Or(cmp.Compare(a[0], b[0]), cmp.Compare(a[1], b[1])) })
	out, pos := make([]byte, 0, len(data)), 0
	for _, span := range spans {
		if span[0] >= pos {
			out = append(append(out, data[pos:span[0]]...), Redacted...)
		}
		pos = max(pos, span[1])
	}
	return append(out, data[pos:]...)
}

// spanUnion is the spans of a and b (each sorted and apart), sorted and apart: overlapping ones are one.
func spanUnion(a, b [][2]int) [][2]int {
	out := make([][2]int, 0, len(a)+len(b))
	for i, j := 0, 0; i < len(a) || j < len(b); {
		var next [2]int
		if j >= len(b) || i < len(a) && a[i][0] <= b[j][0] {
			next, i = a[i], i+1
		} else {
			next, j = b[j], j+1
		}
		if n := len(out); n > 0 && next[0] < out[n-1][1] {
			out[n-1][1] = max(out[n-1][1], next[1])
		} else {
			out = append(out, next)
		}
	}
	return out
}

// textAfter is data as it reads with cut's spans (sorted, apart) as <redacted>; back maps a position in it to one in data, and a
// span that ends inside a <redacted> takes all of it.
func textAfter(data []byte, cut [][2]int) (text []byte, back func(p int, end bool) int) {
	text, marks, at := make([]byte, 0, len(data)), make([]int, 0, len(cut)), 0
	for _, c := range cut {
		text = append(text, data[at:c[0]]...)
		marks = append(marks, len(text))
		text = append(text, Redacted...)
		at = c[1]
	}
	text = append(text, data[at:]...)
	return text, func(p int, end bool) int {
		i, _ := slices.BinarySearch(marks, p+1)
		if i--; i < 0 {
			return p
		}
		if p < marks[i]+len(Redacted) {
			if end && p > marks[i] {
				return cut[i][1]
			}
			return cut[i][0]
		}
		return p - marks[i] - len(Redacted) + cut[i][1]
	}
}

// cookieFound is a cookie value a pass met, as positions in data: read stops where Python's shape does (the text the passes after
// it read); long says its line went on past that.
type cookieFound struct {
	at, read int
	long     bool
}

// cookiesAfter is what the cookie pass with head met in data as cut leaves it. Counted first, so the slice is sized once.
func cookiesAfter(data []byte, cut [][2]int, head *regexp.Regexp) []cookieFound {
	text, back := textAfter(data, cut)
	n := 0
	cookieSpans(text, head, func(int, int, bool) { n++ })
	found := make([]cookieFound, 0, n)
	cookieSpans(text, head, func(start, end int, long bool) {
		found = append(found, cookieFound{back(start, false), back(end, true), long})
	})
	return found
}

// cookieRead is the spans found's values were read to.
func cookieRead(found []cookieFound) [][2]int {
	read := make([][2]int, len(found))
	for i, f := range found {
		read[i] = [2]int{f.at, f.read}
	}
	return read
}

// cookieHidden is found's values, a long one's to the end of its line as rests (sorted, apart) leave data: a line break inside a
// rests span is gone, as dropRests met it. The values come in order, so one line end serves every value on its line and the
// walk is linear.
func cookieHidden(data []byte, found []cookieFound, rests [][2]int) [][2]int {
	hidden := make([][2]int, len(found))
	lineEnd, j := -1, 0
	for i, f := range found {
		stop := f.read
		if f.long {
			if stop > lineEnd {
				for lineEnd = run(data, stop, "\r\n"); ; lineEnd = run(data, rests[j][1], "\r\n") {
					for j < len(rests) && rests[j][1] <= lineEnd {
						j++
					}
					if lineEnd == len(data) || j == len(rests) || rests[j][0] > lineEnd {
						break
					}
				}
			}
			stop = lineEnd
		}
		hidden[i] = [2]int{f.at, stop}
	}
	return hidden
}

// pemMarks calls mark for each old-shape marker in the text as cut leaves it (nil: as it is), with where its words start and may
// end. A marker in a cut span is gone, and words stop where one starts: the span reads <redacted>.
func pemMarks(data []byte, cut [][2]int, mark func(at int, end bool, words, last int)) {
	run, c := 0, 0
	for at := 0; ; at++ { // -----(BEGIN|END), leftmost and one after another, as Python's PEM_AT finds them
		i := bytes.Index(data[at:], []byte("-----"))
		if i < 0 {
			return
		}
		at += i
		words := at + len("-----BEGIN")
		end := !bytes.HasPrefix(data[at+5:], []byte("BEGIN"))
		if end {
			if words = at + len("-----END"); !bytes.HasPrefix(data[at+5:], []byte("END")) {
				continue
			}
		}
		if run <= at { // a run holds every marker in it: each run is read once
			for run = at; run < len(data) && isPEMWord(data[run]); run++ {
			}
		}
		last, from := run, at
		at = words - 1
		if cut != nil {
			for c < len(cut) && cut[c][1] <= from {
				c++
			}
			if c < len(cut) {
				if cut[c][0] < words {
					continue
				}
				last = min(run, cut[c][0])
			}
		}
		mark(from, end, words, last)
	}
}

// pemWalk is the old shape's spans, as a regular expression finds them: from each BEGIN outside the last span, with the longest words
// that still have an END after them, to the first END after those words, with that END's longest words.
func pemWalk(data []byte, keys []int, cut [][2]int) [][2]int {
	longest := func(words, last int) int { // the end of the last PRIVATE KEY----- in data[words:last], or -1
		i, _ := slices.BinarySearch(keys, last+1)
		if i == 0 || keys[i-1] < words+len(pemKey) {
			return -1
		}
		return keys[i-1]
	}
	ends := make([]int, 0, bytes.Count(data, []byte("-----END")))
	fits := make([]int, 0, cap(ends))
	pemMarks(data, cut, func(at int, end bool, words, last int) {
		if fit := longest(words, last); end && fit >= 0 {
			ends, fits = append(ends, at), append(fits, fit)
		}
	})
	spans := make([][2]int, 0, 4) // never nil: cookieHidden walks it (nilaway)
	pos := 0
	pemMarks(data, cut, func(at int, end bool, words, last int) {
		if end || at < pos || len(ends) == 0 {
			return
		}
		if fit := longest(words, min(last, ends[len(ends)-1])); fit >= 0 {
			j, _ := slices.BinarySearch(ends, fit)
			pos = fits[j]
			spans = append(spans, [2]int{at, pos})
		}
	})
	return spans
}

// isPEMWord is the old shape's class for a marker's words, [A-Z0-9 _-].
func isPEMWord(c byte) bool {
	return c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == ' ' || c == '_' || c == '-'
}
