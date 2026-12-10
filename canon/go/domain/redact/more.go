package redact

import (
	"bytes"
	"regexp"
	"strings"
)

// The shapes Python's scrubber never had (REVIEW-1770 S3). Each is a head a regular expression finds and a value read by hand: a
// value has no longest length, a refused one is decided from its first bytes, and the search goes on after what was read, so no line
// costs more than its length. Each runs only on data that holds a literal it cannot match without.

// quoteOrNot is the quote that may close a key's name: ", ', escaped any number of times, or URL-encoded.
const quoteOrNot = `(?:\\{0,7}["']|%22)?`

// secretNames are the names whose value is a secret, the longer first where one begins another.
const secretNames = `secret[_-]?access[_-]?key|private[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?key|access[_-]?token|` +
	`refresh[_-]?token|auth[_-]?token|session[_-]?token|session[_-]?id|id[_-]?token|api[_-]?key|` +
	`x-amz-signature|x-goog-signature|x-amz-security-token|passphrase|password|passwd|mnemonic|credentials?|pwd|token|secret|` +
	`pass|pin|otp|cookie2?`

var (
	// the separator: = or :, as written, as a JSON escape or URL-encoded
	assignHead = regexp.MustCompile(`(?i)(` + secretNames + `)(` + quoteOrNot + `)[` + asciiSpace + `]*(?:[:=]|\\{1,7}u003d|%3d|%3a)[` + asciiSpace + `]*`)
	authHead   = regexp.MustCompile(`(?i)authorization` + quoteOrNot + `[ \t]*[:=][ \t]*(\\{0,7}["'])?` +
		`(?:(basic|bearer|token|digest|apikey|api-key|splunk|bot|oauth|sharedkey|aws4-hmac-sha256)[ \t]+)?`)
	bearerHead = regexp.MustCompile(`(?i)\bbearer(?:[\t\n\v\f\r \x{a0}\x{2000}-\x{200a}\x{202f}\x{3000}]|%20)+`)
	queryHead  = regexp.MustCompile(`(?i)(?:[?&;]|&amp;)(sig|signature|hmac|hdnts|x-amz-signature|x-amz-security-token|x-amz-credential|` +
		`x-goog-signature|x-goog-credential|key|code|auth|session|sessionid|jwt|ticket|sas|apikey|secret|pass)=`)
	pathHead = regexp.MustCompile(`(?i)/(?:reset|reset[_-]password|password[_-]reset|invite|invitation|verify|verification|activate|` +
		`activation|magic|magic[_-]link|confirm|unsubscribe|token)/`)
	emptyUser = regexp.MustCompile(`://:[^` + asciiSpace + `/@<][^` + asciiSpace + `/@]{0,255}@`)
	webhook   = regexp.MustCompile(`(?i)(hooks\.slack(?:-gov)?\.com/(?:services|workflows|triggers)/|discord(?:app)?\.com/api/webhooks/)[A-Za-z0-9_/-]+`)
	// keyLine is a line that is nothing but the first line of a DER key or certificate: base64 that starts "MII".
	keyLine = regexp.MustCompile(`(?m)^([ \t]*)MII[A-Za-z0-9+/]{40,}={0,2}([ \t\r]*)$`)
	// foldedCookieHead is cookieHead as it reads a Kelvin sign.
	foldedCookieHead = regexp.MustCompile(`(?i)\bcookie2?[` + asciiSpace + `]*:`)
	// pgpBlock is a whole key whose lines may be PGP's.
	pgpBlock = regexp.MustCompile(`(?s)` + pemBeginShape + `.*?` + pemEndShape)
	// wideKey is the key Python's shape leaves when its body holds a marker (a stray "-----", another key's END line) or its words do
	// not read as words. It runs after Python's, which has hidden every key it takes, so its END never reaches into the next key.
	wideKey = regexp.MustCompile(`(?s)-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----`)
)

// providerTokens are tokens their own prefix names.
var providerTokens = []struct {
	pattern *regexp.Regexp
	literal string
}{
	{regexp.MustCompile(`\bgithub_pat_[A-Za-z0-9_]{20,}`), "github_pat_"},
	{regexp.MustCompile(`\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}`), "k_"},
	{regexp.MustCompile(`\bwhsec_[A-Za-z0-9+/=]{16,}`), "whsec_"},
	{regexp.MustCompile(`\bnpm_[A-Za-z0-9]{30,}`), "npm_"},
	{regexp.MustCompile(`\bglpat-[A-Za-z0-9_-]{16,}`), "glpat-"},
}

// nameRoots are what the names in secretNames end with: a root, and what may come after it.
var nameRoots = []struct {
	root string
	then []string
}{
	{"key", []string{""}},
	{"secret", []string{""}},
	{"token", []string{""}},
	{"pass", []string{"", "phrase", "word", "wd"}},
	{"pwd", []string{""}},
	{"credential", []string{"", "s"}},
	{"mnemonic", []string{""}},
	{"pin", []string{""}},
	{"otp", []string{""}},
	{"cookie", []string{"", "2"}},
	{"signature", []string{""}},
	{"session", []string{"_id", "-id", "id"}},
}

// mayAssign says low (data in lower case) holds what assignHead cannot match without: the end of a secret's name with, past a quote
// and spaces, a byte a separator or an escaped quote begins with. A log's own words hold "pin" or "pass" on thousands of lines
// (mapping, passes); the pattern, which costs microseconds a line, runs only where one of them is followed as a name is.
func mayAssign(low []byte) bool {
	for _, name := range nameRoots {
		for from := 0; ; {
			i := bytes.Index(low[from:], []byte(name.root))
			if i < 0 {
				break
			}
			from += i + 1
			rest := low[from-1+len(name.root):]
			for _, then := range name.then {
				if len(rest) >= len(then) && string(rest[:len(then)]) == then && separates(rest[len(then):]) {
					return true
				}
			}
		}
	}
	return false
}

// separates says rest begins as what follows a name in assignHead does.
func separates(rest []byte) bool {
	j := 0
	if j < len(rest) && (rest[j] == '"' || rest[j] == '\'') {
		j++
	}
	for j < len(rest) && isSpace(rest[j]) {
		j++
	}
	return j < len(rest) && strings.IndexByte(":=%\\", rest[j]) >= 0
}

// scanValues replaces what value says is a secret after each match of head. value gets the match's indices and answers the secret's
// bounds in data, or false.
func scanValues(data []byte, head *regexp.Regexp, value func(data []byte, loc []int) (from, to int, ok bool)) []byte {
	var out []byte
	at, from := 0, 0
	for from < len(data) {
		loc := head.FindSubmatchIndex(data[from:])
		if loc == nil {
			break
		}
		for i := range loc {
			if loc[i] >= 0 {
				loc[i] += from
			}
		}
		next := loc[1]
		if start, end, ok := value(data, loc); ok && end > start && start >= at {
			out = append(out, data[at:start]...)
			out = append(out, Redacted...)
			at, next = end, end
		}
		from = max(next, loc[0]+1)
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

// submatch is the text of group n of a match.
func submatch(data []byte, loc []int, n int) []byte {
	if loc[2*n] < 0 {
		return nil
	}
	return data[loc[2*n]:loc[2*n+1]]
}

// run is where the bytes from at that are none of stop end.
func run(data []byte, at int, stop string) int {
	for at < len(data) && strings.IndexByte(stop, data[at]) < 0 {
		at++
	}
	return at
}

// A value without quotes ends at one of these.
const bareStop = " \t\n\r\f\v\"'&,;}]"

// openingQuote is the quote a value begins with: how many backslashes escape it, the quote, and its length (0: none).
func openingQuote(data []byte, at int) (escapes int, quote byte, length int) {
	if bytes.HasPrefix(data[at:], []byte("%22")) {
		return 0, '%', 3
	}
	i := at
	for i < len(data) && i-at < 8 && data[i] == '\\' {
		i++
	}
	if i < len(data) && (data[i] == '"' || data[i] == '\'') {
		return i - at, data[i], i - at + 1
	}
	return 0, 0, 0
}

// closingQuote is where a quoted value that begins at at ends: before the same quote escaped the same way, or at the end of its line.
func closingQuote(data []byte, at, escapes int, quote byte) int {
	backslashes := 0
	for i := at; i < len(data); i++ {
		switch c := data[i]; {
		case c == '\n' || c == '\r':
			return i
		case quote == '%':
			if c == '&' || c == ' ' || bytes.HasPrefix(data[i:], []byte("%22")) {
				return i
			}
		case c == '\\':
			backslashes++
			continue
		case c == quote && (escapes == 0 && backslashes%2 == 0 || escapes != 0 && backslashes == escapes):
			return i - escapes
		}
		backslashes = 0
	}
	return len(data)
}

// notASecret are values a log writes where no value is.
var notASecret = []string{"null", "undefined", "true", "false", "nil", "none", "(null)", "[object", "yes", "no", "include", "omit",
	"required"}

func isPlaceholder(value []byte) bool {
	if len(value) > len("undefined") {
		return false
	}
	for _, word := range notASecret {
		if strings.EqualFold(string(value), word) {
			return true
		}
	}
	return false
}

// hidden says value begins with what an earlier shape left, or is a form that holds no secret: <5 chars>, <nil>, <private>.
func hidden(value []byte) bool { return len(value) != 0 && value[0] == '<' }

// assigned is the value of name = value where name is a secret's. Quoted values are read to their closing quote, so one with spaces,
// one escaped inside another string and one of any length are hidden whole.
//
// Here and below a value is refused from its first bytes, or because it is short: a refusal that first read a long value to its end
// would read it again for every head inside it.
func assigned(data []byte, loc []int) (from, to int, ok bool) {
	name := strings.ToLower(string(submatch(data, loc, 1)))
	quotedName := len(submatch(data, loc, 2)) != 0
	afterAlnum := loc[0] > 0 && isAlnum(data[loc[0]-1])
	start := loc[1]
	escapes, quote, length := openingQuote(data, start)
	start += length
	cookie := strings.HasPrefix(name, "cookie")
	short := name == "pass" || name == "pin" || name == "otp" || strings.HasPrefix(name, "session") && strings.HasSuffix(name, "id") ||
		strings.HasPrefix(name, "credential")
	switch {
	case start >= len(data) || hidden(data[start:]):
		return 0, 0, false
	case bytes.HasPrefix(data[start:], []byte("-----BEGIN")): // a key block: its own shape and the block rules take it
		return 0, 0, false
	case length == 0 && (data[start] == '{' || data[start] == '['):
		return 0, 0, false
	case cookie && (!quotedName || length == 0): // Python's cookie shape takes the header; this is the JSON member, "cookie":"..."
		return 0, 0, false
	case short && afterAlnum: // short words that stand inside others (bypass, spin)
		return 0, 0, false
	case afterAlnum && name == "pwd" && data[start] == '/': // OLDPWD=/a/folder
		return 0, 0, false
	}
	var end int
	if length != 0 {
		end = closingQuote(data, start, escapes, quote)
	} else {
		end = run(data, start, bareStop)
	}
	least := 1
	switch {
	case cookie:
	case short: // they count things too (pass: 3)
		least = 4
		if !quotedName && name == "pass" {
			least = 6
		}
	case afterAlnum: // xtoken=, userPassword: — a longer value only, so a counter or a type name stays
		least = 8
	}
	value := data[start:end]
	if len(value) < least || isPlaceholder(value) {
		return 0, 0, false
	}
	return start, end, true // a quoted value keeps its quotes
}

func authorization(data []byte, loc []int) (from, to int, ok bool) {
	quoted, scheme := len(submatch(data, loc, 1)) != 0, strings.ToLower(string(submatch(data, loc, 2)))
	start, least := loc[1], 8
	if start >= len(data) || hidden(data[start:]) {
		return 0, 0, false
	}
	var end int
	switch scheme {
	case "digest", "aws4-hmac-sha256", "sharedkey": // parameters with spaces: the rest of the line
		end, least = run(data, start, "\r\n"), 4
	case "":
		end = run(data, start, " \t\n\r\"',;}]\\")
		if quoted {
			least = 6
		}
	default:
		end, least = run(data, start, " \t\n\r\"',;}]\\"), 4
	}
	value := data[start:end]
	if len(value) < least || isPlaceholder(value) {
		return 0, 0, false
	}
	return start, end, true
}

func bearer(data []byte, loc []int) (from, to int, ok bool) {
	end := run(data, loc[1], " \t\n\r\"',;<>\\")
	if end-loc[1] < 8 {
		return 0, 0, false
	}
	return loc[1], end, true
}

func query(data []byte, loc []int) (from, to int, ok bool) {
	name := strings.ToLower(string(submatch(data, loc, 1)))
	end := run(data, loc[1], " \t\n\r\"'&#<>\\")
	least := 1
	switch name {
	case "key", "code", "auth", "session", "sessionid", "jwt", "ticket", "sas", "apikey", "secret", "pass":
		least = 8 // ?code=404 and ?key=name say nothing
	}
	if end-loc[1] < least {
		return 0, 0, false
	}
	return loc[1], end, true
}

// pathToken is a long mixed segment after a path that hands out one-time links.
func pathToken(data []byte, loc []int) (from, to int, ok bool) {
	end := loc[1]
	letter, digit := false, false
	for end < len(data) {
		c := data[end]
		switch {
		case c >= '0' && c <= '9':
			digit = true
		case isAlnum(c):
			letter = true
		case c == '_' || c == '-' || c == '~':
		default:
			if c == '.' { // a file name
				return 0, 0, false
			}
			return loc[1], end, end-loc[1] >= 16 && letter && digit
		}
		end++
	}
	return loc[1], end, end-loc[1] >= 16 && letter && digit
}

// more hides what Python's shapes leave: other Authorization schemes, URL signatures and one-time links, more key names, values in
// escaped and URL-encoded text and of any length, more providers' tokens.
// low is the data in lower case as it was before the earlier shapes ran, which add no literal; has says it holds one of the literals,
// and folded that it holds a letter a (?i) pattern folds, which low does not show.
func more(data, low []byte, folded bool, has func(...string) bool) []byte {
	if folded {
		data = replaceCookies(data, foldedCookieHead)
	}
	if bytes.Contains(data, []byte("-----BEGIN")) {
		data = wideKey.ReplaceAll(data, []byte(Redacted))
	}
	if bytes.Contains(data, []byte("PRIVATE KEY BLOCK-----")) {
		data = pgpBlock.ReplaceAll(data, []byte(Redacted))
	}
	if has("authorization") {
		data = scanValues(data, authHead, authorization)
	}
	if has("bearer") {
		data = scanValues(data, bearerHead, bearer)
	}
	if bytes.IndexByte(data, '=') >= 0 && (bytes.IndexByte(data, '?') >= 0 || bytes.IndexByte(data, '&') >= 0) {
		data = scanValues(data, queryHead, query)
	}
	if has("://") {
		data = scanValues(data, pathHead, pathToken)
		data = emptyUser.ReplaceAll(data, []byte("://:"+Redacted+"@"))
	}
	if has("hooks.slack") || has("/api/webhooks/") {
		data = webhook.ReplaceAll(data, []byte("${1}"+Redacted))
	}
	for _, token := range providerTokens {
		if bytes.Contains(data, []byte(token.literal)) {
			data = token.pattern.ReplaceAll(data, []byte(Redacted))
		}
	}
	if bytes.ContainsAny(data, ":=%\\") && (folded || mayAssign(low)) {
		data = scanValues(data, assignHead, assigned)
	}
	if bytes.Contains(data, []byte("MII")) {
		data = keyLine.ReplaceAll(data, []byte("${1}"+Redacted+"${2}"))
	}
	return data
}
