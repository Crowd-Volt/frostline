package redact

import (
	"bytes"
	"regexp"
	"slices"
	"strings"
)

// Redacted is what a scrubbed value becomes.
const Redacted = "<redacted>"

// asciiSpace is Python's \s in a bytes pattern: it includes the vertical tab, which Go's \s does not.
const asciiSpace = ` \t\n\r\f\v`

// Python's patterns read bytes, so its (?i) folds ASCII only. Go's also reads the Kelvin sign as k and the long s as s: a shape
// that stands for one of Python's never says (?i) of a k or an s, or it takes less than Python's later shapes would (REVIEW-1770b
// S6). more.go reads those spellings.

// A value longer than Python's shapes read goes whole, but only after every shape has run: what is left of it may name the next
// secret. Until then its marker ends in a byte that says how far it goes, one that every shape reads as it reads the > it stands for.
const (
	markHead    = "<redacted"
	restOfValue = markHead + "\x00" // to where a value without quotes ends
	restOfLine  = markHead + "\x01" // to the end of the line
	// assignMax is how long a value Python's key=value shape reads, in bytes; Go's {1,128} counts characters.
	assignMax = 128
	// cookieMax is how much of a line Python's cookie shape reads; RE2 repeats no more than 1000 times, so it is read by hand.
	cookieMax = 4096
)

var tokenShapes = []*regexp.Regexp{
	regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{20,}\b`),
	regexp.MustCompile(`\bAKIA[0-9A-Z]{16}\b`),
	regexp.MustCompile(`\bASIA[0-9A-Z]{16}\b`),
	regexp.MustCompile(`\bAIza[0-9A-Za-z_-]{35}\b`),
	regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{20,}\b`),
	regexp.MustCompile(`\bxox[baprs]-[A-Za-z0-9-]{10,}\b`),
	regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b`),
	regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b`),
	regexp.MustCompile(`(?i:authorization)[` + asciiSpace + `]*:[` + asciiSpace + `]*(?:(?i:bearer)[` + asciiSpace + `]+)?[A-Za-z0-9._~+/=-]{8,}`),
	regexp.MustCompile(`\b(?i:bearer)[` + asciiSpace + `]+[A-Za-z0-9._~+/=-]{8,}`),
	// PEM private keys: pemKeys, Python's pem_keys.
	nil,
	// Cookie / Set-Cookie header values: cookieValue.
	nil,
	// scheme://user:password@host: userinfo.
	nil,
	regexp.MustCompile(`Fl-[A-Za-z0-9_-]{12,}`),
	regexp.MustCompile(`(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?`),
}

const (
	pemSlot      = 10
	cookieSlot   = 11
	userinfoSlot = 12
)

// internalName is the launcher's folder name, which logs carry in paths; a scrubbed line shows "launch" in its place. The
// recorded oracle (testdata/scrub_oracle.json) spells it {internal} and {Internal}, so a tree that renames it keeps the cases.
const internalName = "demoapp-launch"

var (
	cookieHead = regexp.MustCompile(`\b[cC][oO][oO][kK][iI][eE]2?[` + asciiSpace + `]*:`)
	userinfo   = regexp.MustCompile(`://([^` + asciiSpace + `/@:]{1,128}:[^` + asciiSpace + `/@]{1,256})@`)
	keyNames   = `(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)`
	// assignment is key = / key: value; the name may not follow a letter or digit (checked by hand), and a letter or digit after it
	// cannot reach the separator, so the lookahead Python spells needs no check.
	assignment = regexp.MustCompile(`(` + asciiAnyCase(keyNames) + `["']?[` + asciiSpace + `]*[:=][` + asciiSpace + `]*)("[^"]{1,128}"|'[^']{1,128}'|[^` + asciiSpace + `"'&,;}\]]{1,128})`)
	email      = regexp.MustCompile(`[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}`)
	ipAddress  = regexp.MustCompile(`(?:(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])`)
	internal   = regexp.MustCompile(`(?i)` + regexp.QuoteMeta(internalName))
)

// asciiAnyCase is pattern with each of its small letters in either ASCII case. pattern has no letter inside a class or an escape.
func asciiAnyCase(pattern string) string {
	var out strings.Builder
	for _, c := range pattern {
		if c >= 'a' && c <= 'z' {
			out.WriteString("[" + string(c) + string(c-'a'+'A') + "]")
		} else {
			out.WriteRune(c)
		}
	}
	return out.String()
}

// Scrub redacts secret values and sensitive shapes from data. secrets are replaced first, the longest first so a whole value is
// never masked by its own part. With redactIPEmail, e-mail addresses (but not example or test ones) and public IP addresses go too.
// The shapes are Python's scrub_bytes, then the ones it never had (more.go), which run on its result and so only hide more.
// The time it takes grows with the length of data and no faster: bytes an app wrote to its log choose what it runs on.
func Scrub(data []byte, secrets [][]byte, redactIPEmail bool) []byte {
	if len(data) == 0 {
		return data
	}
	values := slices.Clone(secrets)
	values = slices.DeleteFunc(values, func(v []byte) bool { return len(v) == 0 })
	slices.SortStableFunc(values, func(a, b []byte) int { return len(b) - len(a) })
	for _, v := range values {
		data = bytes.ReplaceAll(data, v, []byte(Redacted))
	}
	data = textCommandAfter(data)
	// Each pattern below needs a literal in the line to match at all, so a line without it never runs the pattern (an engine with no
	// backtracking still costs microseconds per pattern per line, and a log has hundreds of thousands of lines). What a redaction
	// leaves behind is `<redacted>`, which makes no new literal, so the lowercase copy taken now stays good for every step after it.
	low := lowerASCII(data)
	// a (?i) pattern also reads the Kelvin sign as k and the long s as s, which no lowercase copy shows
	folded := bytes.Contains(data, []byte("\u212a")) || bytes.Contains(data, []byte("\u017f"))
	has := func(literals ...string) bool {
		if folded {
			return true
		}
		for _, l := range literals {
			if bytes.Contains(low, []byte(l)) {
				return true
			}
		}
		return false
	}
	if has("key", "secret", "token", "pass", "pwd") && bytes.ContainsAny(data, ":=") {
		data = replaceAssignments(data)
	}
	for i, shape := range tokenShapes {
		if !shapeCanMatch(i, data, has) {
			continue
		}
		switch i {
		case pemSlot:
			data = pemKeys(data)
		case cookieSlot:
			data = replaceCookies(data, cookieHead)
		case userinfoSlot:
			data = userinfo.ReplaceAll(data, []byte("://"+Redacted+"@"))
		default:
			data = shape.ReplaceAll(data, []byte(Redacted))
		}
	}
	if redactIPEmail {
		data = email.ReplaceAllFunc(data, redactEmail)
		data = replaceIPs(data)
	}
	data = dropRests(more(data, low, folded, has))
	if !has(internalName) {
		return data
	}
	return internal.ReplaceAll(data, []byte("launch"))
}

// HideTokens hides each known secret in data together with the rest of the token it stands in: a secret that is part of a longer
// token would otherwise leave pieces of it that no shape reads as one.
func HideTokens(data []byte, secrets [][]byte) []byte {
	values := slices.DeleteFunc(slices.Clone(secrets), func(v []byte) bool { return len(v) == 0 })
	slices.SortStableFunc(values, func(a, b []byte) int { return len(b) - len(a) })
	for _, secret := range values {
		var out []byte
		at := 0
		for {
			i := bytes.Index(data[at:], secret)
			if i < 0 {
				break
			}
			start, end := at+i, at+i+len(secret)
			for start > at && inToken(data[start-1]) {
				start--
			}
			for end < len(data) && (inToken(data[end]) || data[end] == '=') {
				end++
			}
			out = append(append(out, data[at:start]...), Redacted...)
			at = end
		}
		if out != nil {
			data = append(out, data[at:]...)
		}
	}
	return data
}

func inToken(b byte) bool { return isAlnum(b) || strings.IndexByte("_~+/.-", b) >= 0 }

// lowerASCII is data with its ASCII capitals lowered.
func lowerASCII(data []byte) []byte {
	out := make([]byte, len(data))
	for i, b := range data {
		if b >= 'A' && b <= 'Z' {
			b += 'a' - 'A'
		}
		out[i] = b
	}
	return out
}

// shapeCanMatch says whether tokenShapes[i] can match: the literal every match of it holds is in the data.
func shapeCanMatch(i int, data []byte, has func(...string) bool) bool {
	switch i {
	case 0:
		return bytes.Contains(data, []byte("gh"))
	case 1:
		return bytes.Contains(data, []byte("AKIA"))
	case 2:
		return bytes.Contains(data, []byte("ASIA"))
	case 3:
		return bytes.Contains(data, []byte("AIza"))
	case 4:
		return bytes.Contains(data, []byte("sk-"))
	case 5:
		return bytes.Contains(data, []byte("xox"))
	case 6, 7:
		return bytes.Contains(data, []byte("eyJ"))
	case 8:
		return has("authorization")
	case 9:
		return has("bearer")
	case pemSlot:
		return bytes.Contains(data, []byte("-----BEGIN"))
	case cookieSlot:
		return has("cookie")
	case userinfoSlot:
		return bytes.Contains(data, []byte("://"))
	case 13:
		return bytes.Contains(data, []byte("Fl-"))
	case 14:
		return bytes.Contains(data, []byte("frosty")) || bytes.Contains(data, []byte("labadmin"))
	}
	return true
}

// isSpace is Python's \s on a byte.
func isSpace(b byte) bool { return b == ' ' || b >= '\t' && b <= '\r' }

func isWord(b byte) bool {
	return b == '_' || b >= '0' && b <= '9' || b >= 'a' && b <= 'z' || b >= 'A' && b <= 'Z'
}

func isAlnum(b byte) bool {
	return b >= '0' && b <= '9' || b >= 'a' && b <= 'z' || b >= 'A' && b <= 'Z'
}

// replaceAssignments keeps the key of a key=value secret and redacts the value. A name that follows a letter or digit is not a key
// (a underscore is: MY_API_KEY=, FROSTLINE_NET_TOKEN=).
func replaceAssignments(data []byte) []byte {
	var out []byte
	at, from := 0, 0
	for from <= len(data) {
		loc := assignment.FindSubmatchIndex(data[from:])
		if loc == nil {
			break
		}
		start := from + loc[0]
		quote := data[from+loc[4]]
		quoted := quote == '"' || quote == '\''
		if start > 0 && isAlnum(data[start-1]) || quoted && loc[5]-loc[4] > assignMax+2 {
			from = start + 1
			continue
		}
		out = append(out, data[at:from+loc[3]]...)
		at = from + loc[1]
		marker := Redacted
		if !quoted {
			at = min(at, from+loc[4]+assignMax)
			if run(data, at, bareStop) != at {
				marker = restOfValue
			}
		}
		out = append(out, marker...)
		from = at
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

// dropRests drops what each long value's marker left, and makes the marker an ordinary one.
func dropRests(data []byte) []byte {
	var out []byte
	at, from := 0, 0
	for {
		i := bytes.Index(data[from:], []byte(markHead))
		if i < 0 {
			break
		}
		kind := from + i + len(markHead)
		from = kind
		if kind >= len(data) || data[kind] != restOfValue[len(markHead)] && data[kind] != restOfLine[len(markHead)] {
			continue
		}
		end := kind + 1
		if data[kind] == restOfValue[len(markHead)] {
			end = run(data, end, bareStop)
			if bytes.Contains(data[kind+1:end], []byte(restOfLine)) { // a cookie began inside the value: its line goes too
				end = run(data, end, "\r\n")
			}
		} else {
			end = run(data, end, "\r\n")
		}
		out = append(append(out, data[at:kind]...), '>')
		at, from = end, end
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

// replaceCookies redacts what follows "Cookie:" or "Set-Cookie2:" on its line, and marks the rest of a line longer than Python's
// shape read. Python's \s* before the value may run over line breaks, and gives one character back when nothing but the end of the
// data follows.
func replaceCookies(data []byte, head *regexp.Regexp) []byte {
	var out []byte
	at := 0
	cookieSpans(data, head, func(start, end int, long bool) {
		marker := Redacted
		if long {
			marker = restOfLine
		}
		out = append(append(out, data[at:start]...), marker...)
		at = end
	})
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

// cookieSpans calls span for each cookie value replaceCookies hides, from the name to where Python's shape stops reading; long says
// the line goes on past it.
func cookieSpans(data []byte, head *regexp.Regexp, span func(start, end int, long bool)) {
	from := 0
	for {
		loc := head.FindIndex(data[from:])
		if loc == nil {
			break
		}
		start, pos := from+loc[0], from+loc[1]
		if start == from && start > 0 && isWord(data[start-1]) && isWord(data[start]) { // the slice made a \b the data has not
			from++
			continue
		}
		// \s* in the head ends at the colon; the one after it is greedy.
		run := pos
		for run < len(data) && isSpace(data[run]) {
			run++
		}
		valueAt := run
		if run >= len(data) {
			// nothing after the white space: give characters back until one is not a line break
			valueAt = -1
			for p := run - 1; p >= pos; p-- {
				if data[p] != '\r' && data[p] != '\n' {
					valueAt = p
					break
				}
			}
		}
		if valueAt < 0 {
			from = start + 1
			continue
		}
		end := valueAt
		for end < len(data) && end-valueAt < cookieMax && data[end] != '\r' && data[end] != '\n' {
			end++
		}
		span(start, end, end < len(data) && data[end] != '\r' && data[end] != '\n')
		from = end
	}
}

func redactEmail(match []byte) []byte {
	host := strings.ToLower(string(match[bytes.LastIndexByte(match, '@')+1:]))
	switch {
	case strings.HasSuffix(host, ".test"), strings.HasSuffix(host, ".invalid"),
		host == "example.com", host == "example.org", host == "example.net":
		return match
	}
	return []byte(Redacted)
}

// replaceIPs redacts public IPv4 addresses: not part of a longer run of digits and dots.
func replaceIPs(data []byte) []byte {
	var out []byte
	at, from := 0, 0
	for from < len(data) {
		loc := ipAddress.FindIndex(data[from:])
		if loc == nil {
			break
		}
		start, end := from+loc[0], from+loc[1]
		before := start > 0 && (data[start-1] == '.' || data[start-1] >= '0' && data[start-1] <= '9')
		after := end < len(data) && (data[end] == '.' || data[end] >= '0' && data[end] <= '9')
		if before || after {
			from = start + 1
			continue
		}
		if publicIP(data[start:end]) {
			out = append(out, data[at:start]...)
			out = append(out, Redacted...)
			at = end
		}
		from = end
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

func publicIP(text []byte) bool {
	var o [4]int
	n, cur := 0, 0
	for _, c := range text {
		if c == '.' {
			if n < len(o) {
				o[n] = cur
			}
			n++
			cur = 0
			continue
		}
		cur = cur*10 + int(c-'0')
	}
	if n < len(o) {
		o[n] = cur
	}
	a, b := o[0], o[1]
	switch {
	case a == 10 || a == 127:
		return false
	case a == 0 || a == 169:
		if a == 169 && b == 254 {
			return false
		}
		return a != 0 || o[1] != 0 || o[2] != 0 || o[3] != 0
	case a == 172 && b >= 16 && b <= 31:
		return false
	case a == 192 && (b == 168 || b == 0):
		return false
	}
	return true
}

const textCommand = "frostline-text-cmd "

// textCommandAfter hides the content of a text field the observer logged on its stderr line: `frostline-text-cmd n=3 verb=type
// status=ok responder=UITextField after=<the text> queued_ms=4`. Only the length form `<N chars>`, `<nil>` and `<redacted>` stay.
func textCommandAfter(data []byte) []byte {
	if !bytes.Contains(data, []byte(textCommand)) {
		return data
	}
	var out []byte
	at := 0
	for lineStart := 0; lineStart < len(data); {
		lineEnd := bytes.IndexByte(data[lineStart:], '\n')
		if lineEnd < 0 {
			lineEnd = len(data)
		} else {
			lineEnd += lineStart
		}
		line := data[lineStart:lineEnd]
		for searchFrom := 0; ; {
			i := bytes.Index(line[searchFrom:], []byte(textCommand))
			if i < 0 {
				break
			}
			i += searchFrom
			valueAt := afterValue(line, i+len(textCommand))
			if valueAt < 0 {
				break // no later command on this line has one either: searching again for each would be quadratic
			}
			end, tail := len(line), ""
			if q := bytes.Index(line[valueAt:], []byte(" queued_ms=")); q >= 0 {
				end, tail = valueAt+q, " queued_ms="
			}
			out = append(out, data[at:lineStart+valueAt]...)
			out = append(out, Redacted...)
			out = append(out, tail...)
			at = lineStart + end + len(tail)
			searchFrom = end + len(tail)
			if searchFrom > len(line) {
				break
			}
		}
		lineStart = lineEnd + 1
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

// afterValue is where the value of the first `after=` (at a word boundary, at or after from) that is not already a length, nil or
// redacted begins, or -1.
func afterValue(line []byte, from int) int {
	for p := from; ; {
		i := bytes.Index(line[p:], []byte("after="))
		if i < 0 {
			return -1
		}
		i += p
		p = i + 1
		if i > 0 && isWord(line[i-1]) {
			continue
		}
		value := i + len("after=")
		if !alreadyHidden(line[value:]) {
			return value
		}
	}
}

// lengthForm is `^<[0-9]+ chars>(?: |$)`, read by hand: it is asked once for every after= of a line.
func lengthForm(rest []byte) bool {
	if len(rest) == 0 || rest[0] != '<' {
		return false
	}
	i := 1
	for i < len(rest) && rest[i] >= '0' && rest[i] <= '9' {
		i++
	}
	if i == 1 || !bytes.HasPrefix(rest[i:], []byte(" chars>")) {
		return false
	}
	i += len(" chars>")
	return i == len(rest) || rest[i] == ' '
}

func alreadyHidden(rest []byte) bool {
	return lengthForm(rest) || bytes.HasPrefix(rest, []byte("<nil>")) && (len(rest) == 5 || rest[5] == ' ') ||
		bytes.HasPrefix(rest, []byte(Redacted))
}
