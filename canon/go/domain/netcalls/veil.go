package netcalls

import (
	"bytes"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Veil hides the secrets of a call before anybody reads it: one list of names for headers, addresses, JSON, forms, multipart, XML,
// HTML and other text, and the forms of value that are hidden whatever they are called (a JWT, `Bearer ...`, `Basic ...`). A body
// that cannot be taken apart is not shown at all, with the reason. What it cannot do: a secret under a name nobody thought of, in
// no known form, is still seen. One Veil serves one answer: Hidden is what was hidden in it, so that a reader knows what to ask for.
type Veil struct {
	show   map[string]bool
	hidden map[string]bool
}

// Hidden stands in a secret's place.
const Hidden = "(hidden)"

// Without regard to case and to any sign: Access-Token, access_token and accessToken are the same name.
//
//nolint:gochecknoglobals // fixed lists
var (
	anywhere = []string{"password", "passwd", "passphrase", "passcode", "secret", "token", "authorization", "apikey", "accesskey", "privatekey",
		"cookie", "credential", "signature", "sessionid", "authkey", "masterkey", "signingkey", "encryptionkey", "subscriptionkey", "functionskey"}
	atEnd = []string{"session", "otp", "secwebsocketprotocol", "subscriptionendpoint", "pwd", "userpass", "newpass", "oldpass", "hmac"}
	whole = []string{"key", "keys", "code", "codes", "pin", "pins", "pass", "pwd", "sig", "sid", "auth", "jwt", "otps", "sessions", "sessionkey",
		"authcode", "verificationcode", "smscode", "codeverifier", "mfacode", "pincode", "otpcode", "xauth", "authentication", "xpin", "cvv", "cvc"}
	harmless = []string{"tokentype"}
	nothing  = []string{Hidden, "null", "true", "false", "nil", `""`, "''", `\"\"`}
)

var (
	jwtForm    = regexp.MustCompile(`eyJ[\w-]{4,}\.[\w-]+(?:\.[\w-]*)?`)
	bearerForm = regexp.MustCompile(`(?i)\bBearer(?:\s+|%20|\+)([^\s"'<>,;&]+)`)
	basicForm  = regexp.MustCompile(`(?i)\bBasic(?:\s+|%20|\+)([A-Za-z0-9+/_-]{4,}={0,2})`)
	userForm   = regexp.MustCompile(`(?i)(\b[a-z][a-z0-9+.-]*://[^\s/?#@:"'<>]*):([^\s/?#@"'<>]+)@`)
	tokenForm  = regexp.MustCompile(`(?i)(\bhttps?://)([^\s/?#@:"'<>]+)@`)
	queryForm  = regexp.MustCompile(`([?&#;])([^\s?&#;="'<>]{1,80})=([^\s&#;"'<>]+)`)
	pairHead   = regexp.MustCompile(`(\\?["']?)([A-Za-z_][\w.\-]{0,60})(\\?["']?)(\s*(?:=>|[:=])\s*)`)
	pairValue  = regexp.MustCompile(`^(?:\\"(?:[^"\\]|\\[^"])*\\"|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s"'<>&;,(){}\[\]]+)`)
	bracket    = regexp.MustCompile(`[\[\].]+`)
	element    = regexp.MustCompile(`(?s)(<(?:[\w.-]+:)?([\w.-]+)(?:\s[^<>]*)?>)([^<>]+|<!\[CDATA\[.*?\]\]>)(</)`)
	tagForm    = regexp.MustCompile(`<[^<>]+>`)
	tagName    = regexp.MustCompile(`(?i)\b(?:name|id|property|itemprop|key)\s*=\s*["']?([\w.:\[\]-]+)`)
	tagValue   = regexp.MustCompile(`(?i)(\b(?:value|content)\s*=\s*)("[^"]+"|'[^']+'|[^\s"'>]+)`)
	formBody   = regexp.MustCompile(`^[^\s=&<>]+=[^\s&<>]*(&[^\s=&<>]+=[^\s&<>]*)*$`)
	boundary   = regexp.MustCompile(`boundary="?([^";]+)"?`)
	partName   = regexp.MustCompile(`(?i)\bname=(?:"([^"]*)"|([^\s;"]+))`)
	plistPair  = regexp.MustCompile(`(<key>)([^<>]*)(</key>\s*<(string|data|integer|real)>)([^<>]+)(</)`)
	looksHTML  = regexp.MustCompile(`^\x{feff}?\s*<[!?a-zA-Z]`)
)

// NewVeil hides everything but the names in show; "body" shows a body that cannot be taken apart as it is.
func NewVeil(show []string) *Veil {
	v := &Veil{show: map[string]bool{}, hidden: map[string]bool{}}
	for _, name := range show {
		v.show[plain(name)] = true
	}
	return v
}

// Names are the names of what was hidden, in order.
func (v *Veil) Names() []string { return slices.Sorted(maps.Keys(v.hidden)) }

func plain(name string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= '0' && r <= '9' {
			return r
		}
		return -1
	}, strings.ToLower(name))
}

func (v *Veil) secret(name string) bool {
	word := plain(name)
	parts := bracket.Split(strings.TrimRight(name, "]"), -1) // subscription[keys][auth]
	last := plain(parts[len(parts)-1])
	if v.show[word] || slices.Contains(harmless, word) {
		return false
	}
	return slices.Contains(whole, word) || slices.Contains(whole, last) ||
		slices.ContainsFunc(atEnd, func(end string) bool { return strings.HasSuffix(word, end) }) ||
		slices.ContainsFunc(anywhere, func(part string) bool { return strings.Contains(word, part) })
}

func (v *Veil) hide(name string) string {
	v.hidden[strings.ToLower(printable(name))] = true
	return Hidden
}

// each is text with every match of form put through change, which gets the match's groups.
func each(form *regexp.Regexp, text string, change func(m []string) string) string {
	return form.ReplaceAllStringFunc(text, func(found string) string { return change(form.FindStringSubmatch(found)) })
}

// printable puts a mark in the place of every character that could steer a terminal.
func printable(text string) string {
	return strings.Map(func(r rune) rune {
		if r == '\t' || r == '\n' || r == '\r' {
			return r
		}
		if unicode.IsControl(r) || unicode.Is(unicode.Bidi_Control, r) {
			return utf8.RuneError
		}
		return r
	}, strings.ToValidUTF8(text, string(utf8.RuneError)))
}

// loginPair says that a `Basic` value is name:password in base64.
func loginPair(text string) bool {
	text = strings.TrimRight(strings.NewReplacer("-", "+", "_", "/").Replace(text), "=")
	raw, err := base64.RawStdEncoding.DecodeString(text)
	return err == nil && bytes.IndexByte(raw, ':') >= 0
}

// unquoted is a name or a value of a query as it was before it went into the address; text that is not of that form stays as it is.
func unquoted(text string) string {
	plain := make([]byte, 0, len(text))
	for i := 0; i < len(text); i++ {
		switch text[i] {
		case '+':
			plain = append(plain, ' ')
		case '%':
			if i+2 >= len(text) {
				return text
			}
			char, err := hex.DecodeString(text[i+1 : i+3])
			if err != nil {
				return text
			}
			plain = append(plain, char[0])
			i += 2
		default:
			plain = append(plain, text[i])
		}
	}
	return string(plain)
}

// Text is any text: values of a known form, passwords and named values in addresses, `name: value` and `name=value`.
func (v *Veil) Text(text string) string {
	if !v.show["jwt"] {
		text = jwtForm.ReplaceAllStringFunc(text, func(string) string { return v.hide("jwt") })
	}
	if !v.show["bearer"] {
		text = each(bearerForm, text, func(m []string) string {
			if strings.HasPrefix(m[1], Hidden) {
				return m[0]
			}
			return "Bearer " + v.hide("bearer")
		})
	}
	if !v.show["basic"] {
		text = each(basicForm, text, func(m []string) string {
			if !loginPair(m[1]) {
				return m[0]
			}
			return "Basic " + v.hide("basic")
		})
	}
	if !v.show["userpassword"] {
		text = each(userForm, text, func(m []string) string { return m[1] + ":" + v.hide("user password") + "@" })
		text = each(tokenForm, text, func(m []string) string { return m[1] + v.hide("user password") + "@" })
	}
	text = each(queryForm, text, func(m []string) string {
		name := unquoted(m[2])
		if m[3] == Hidden {
			return m[0]
		}
		if v.secret(name) {
			return m[1] + m[2] + "=" + v.hide(name)
		}
		if seen, hid := v.inner(name, m[3]); hid {
			return m[1] + m[2] + "=" + seen
		}
		return m[0]
	})
	return printable(v.pairs(text))
}

const quotedMax = 4 // an address in an address in an address: what is quoted more often is hidden whole

// inner is the value of a query under name, which can be an address itself (where to go on after a sign-in), and whether it hid anything.
func (v *Veil) inner(name, value string) (seen string, hid bool) {
	said := value
	for range quotedMax {
		said = unquoted(said)
	}
	if said == value {
		return value, false
	}
	if unquoted(said) != said {
		return v.hide(name), true
	}
	seen = v.Text(said)
	return seen, seen != printable(said)
}

// pairs hides the value of each `name: value` and `name=value` with a secret's name. Behind a name that is none it goes on with the
// value, which can be a pair itself: "login failed: token=...", or a YAML key with its members below it.
func (v *Veil) pairs(text string) string {
	var out strings.Builder
	for {
		at := pairHead.FindStringSubmatchIndex(text)
		if at == nil {
			break
		}
		name, start := text[at[4]:at[5]], at[1]
		out.WriteString(text[:start])
		text = text[start:]
		if !v.secret(name) {
			continue // the value is read with what follows: it can be a pair itself
		}
		value := pairValue.FindString(text)
		if value == "" || slices.Contains(nothing, value) || strings.HasPrefix(value, Hidden) {
			continue
		}
		end, quote := len(value), ""
		switch {
		case strings.HasPrefix(value, `\"`):
			quote = `\"`
		case value[0] == '"' || value[0] == '\'':
			quote = value[:1]
		case wholeLine(name): // Authorization: Token abc; Cookie: a=1; b=2
			end += len(restOfLine.FindString(text[end:]))
		}
		out.WriteString(quote + v.hide(name) + quote)
		text = text[end:]
	}
	return out.String() + text
}

var restOfLine = regexp.MustCompile(`^[^\r\n"'<>\\]*`)

func wholeLine(name string) bool {
	word := plain(name)
	return strings.Contains(word, "authorization") || strings.Contains(word, "cookie")
}

// Headers are the headers as they may be shown.
func (v *Veil) Headers(headers map[string]string) map[string]string {
	out := map[string]string{}
	for name, value := range headers {
		switch {
		case v.show[plain(name)]:
			value = printable(value)
		case v.secret(name) && value != "":
			value = v.hide(name)
		default:
			value = v.Text(value)
		}
		out[printable(name)] = value
	}
	return out
}

// member is one member of a JSON object, in its place.
type member struct {
	value any
	name  string
}

var errDeep = errors.New("nested too deep")

// readJSON reads one value and keeps the order of members: map as []member, list as []any, number as json.Number.
func readJSON(decoder *json.Decoder, depth int) (any, error) {
	if depth > 200 {
		return nil, errDeep
	}
	token, err := decoder.Token()
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller only asks whether it is JSON
	}
	switch token {
	case json.Delim('{'):
		object := []member{}
		for decoder.More() {
			name, wrong := decoder.Token()
			if wrong != nil {
				return nil, wrong //nolint:wrapcheck // as above
			}
			value, wrong := readJSON(decoder, depth+1)
			if wrong != nil {
				return nil, wrong
			}
			key, _ := name.(string)
			object = append(object, member{name: key, value: value})
		}
		_, err = decoder.Token()
		return object, err //nolint:wrapcheck // as above
	case json.Delim('['):
		list := []any{}
		for decoder.More() {
			value, wrong := readJSON(decoder, depth+1)
			if wrong != nil {
				return nil, wrong
			}
			list = append(list, value)
		}
		_, err = decoder.Token()
		return list, err //nolint:wrapcheck // as above
	}
	return token, nil
}

func parseJSON(text string) (any, error) {
	decoder := json.NewDecoder(strings.NewReader(text))
	decoder.UseNumber()
	value, err := readJSON(decoder, 0)
	if err != nil {
		return nil, err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("more behind the value")
	}
	return value, nil
}

func writeJSON(out *bytes.Buffer, value any) {
	switch v := value.(type) {
	case []member:
		out.WriteByte('{')
		for i, m := range v {
			if i > 0 {
				out.WriteByte(',')
			}
			writeText(out, m.name)
			out.WriteByte(':')
			writeJSON(out, m.value)
		}
		out.WriteByte('}')
	case []any:
		out.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				out.WriteByte(',')
			}
			writeJSON(out, item)
		}
		out.WriteByte(']')
	case string:
		writeText(out, v)
	default:
		raw, _ := json.Marshal(v)
		out.Write(raw)
	}
}

func writeText(out *bytes.Buffer, text string) {
	encoder := json.NewEncoder(out)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(text)
	out.Truncate(out.Len() - 1) // its line end
}

// walk hides what is secret below value, whose member name is name ("" for none); changed says that it hid anything.
func (v *Veil) walk(value any, name string, named bool) (seen any, changed bool) {
	if named && v.show[plain(name)] {
		return value, false
	}
	if named && v.secret(name) && !empty(value) {
		return v.hide(name), true // a whole object too: everything below such a name
	}
	switch item := value.(type) {
	case []member:
		push := slices.ContainsFunc(item, func(m member) bool { return slices.Contains([]string{"keys", "p256dh", "serverkey"}, plain(m.name)) })
		named := namedValue(item)
		out := make([]member, len(item))
		for i, m := range item {
			key, below, hid := m.name, any(nil), false
			if jwtForm.MatchString(key) {
				key, changed = v.Text(key), true
			}
			// the address of a push subscription lies beside its keys: who has it can push to this phone. Any other endpoint is only an address
			switch {
			case push && plain(m.name) == "endpoint" && !empty(m.value) && !v.show["endpoint"]:
				below, hid = v.hide(m.name), true
			case named != "" && plain(m.name) == "value" && v.secret(named) && !empty(m.value):
				below, hid = v.hide(named), true
			case named != "" && plain(m.name) == "key": // the name of the value beside it, no key
				below, hid = v.walk(m.value, "", false)
			default:
				below, hid = v.walk(m.value, m.name, true)
			}
			out[i], changed = member{name: key, value: below}, changed || hid
		}
		return out, changed
	case []any:
		out := make([]any, len(item))
		for i := range item {
			var hid bool
			out[i], hid = v.walk(item[i], "", false)
			changed = changed || hid
		}
		return out, changed
	case string:
		seen := v.words(item)
		return seen, seen != item
	}
	return value, false
}

// namedValue is what an object calls the value beside the name: {"name": "password", "value": "..."}, or with "key" or "field"; "" when it is none.
func namedValue(item []member) string {
	name, value := "", false
	for _, m := range item {
		switch text, isText := m.value.(string); plain(m.name) {
		case "name", "key", "field":
			if isText {
				name = text
			}
		case "value":
			value = true
		}
	}
	if !value {
		return ""
	}
	return name
}

// words is a text that may hold JSON itself.
func (v *Veil) words(text string) string {
	if start := strings.TrimSpace(text); strings.HasPrefix(start, "{") || strings.HasPrefix(start, "[") {
		if inner, err := v.json(text); err == nil {
			return inner
		}
	}
	return v.Text(text)
}

func empty(value any) bool {
	switch v := value.(type) {
	case nil, bool:
		return true
	case string:
		return v == ""
	case []any:
		return len(v) == 0
	case []member:
		return len(v) == 0
	}
	return false
}

func (v *Veil) json(text string) (string, error) {
	value, err := parseJSON(text)
	if err != nil {
		return "", err
	}
	seen, changed := v.walk(value, "", false)
	if !changed {
		return printable(text), nil
	}
	var out bytes.Buffer
	writeJSON(&out, seen)
	return printable(out.String()), nil
}

func (v *Veil) form(text string) string {
	parts := strings.Split(text, "&")
	for i, part := range parts {
		key, value, _ := strings.Cut(part, "=")
		name := unquoted(key)
		switch {
		case value == "" || v.show[plain(name)]:
		case v.secret(name):
			parts[i] = key + "=" + v.hide(name)
		default:
			said := unquoted(value)
			if seen := v.words(said); seen != said {
				parts[i] = key + "=" + seen
			}
		}
	}
	return printable(strings.Join(parts, "&"))
}

// markup is XML and HTML: <password>...</password>, and the value beside a name in one tag (<input name=... value=...>, <meta name=...
// content=...>); attributes are `name=value` for Text.
func (v *Veil) markup(text string) string {
	list := strings.Contains(text, "<plist")
	if list { // <key>password</key><string>...</string>: the key is a name
		text = each(plistPair, text, func(m []string) string {
			if !v.secret(m[2]) {
				return m[0]
			}
			return m[1] + m[2] + m[3] + v.hide(m[2]) + m[6]
		})
	}
	text = each(element, text, func(m []string) string {
		name := m[2]
		if by := tagName.FindStringSubmatch(m[1]); len(by) == 2 && !v.secret(name) {
			name = by[1] // <param name="password">...</param>
		}
		if !v.secret(name) || strings.TrimSpace(m[3]) == "" || m[3] == Hidden || list && m[2] == "key" {
			return m[0]
		}
		return m[1] + v.hide(name) + m[4]
	})
	text = tagForm.ReplaceAllStringFunc(text, func(tag string) string {
		name := tagName.FindStringSubmatch(tag)
		if len(name) < 2 || !v.secret(name[1]) {
			return tag
		}
		return each(tagValue, tag, func(m []string) string {
			if strings.Contains(m[2], Hidden) {
				return m[0]
			}
			return m[1] + `"` + v.hide(name[1]) + `"`
		})
	})
	return v.Text(text)
}

var errParts = errors.New("not a whole multipart body")

func header(headers map[string]string, name string) string {
	for key, value := range headers {
		if strings.EqualFold(key, name) {
			return value
		}
	}
	return ""
}

func (v *Veil) multipart(body []byte, mark string) (string, error) {
	if !utf8.ValidString(mark) || mark == "" {
		return "", errParts
	}
	pieces := bytes.Split(append([]byte("\r\n"), body...), []byte("\r\n--"+mark))
	out := []string{}
	for _, piece := range pieces[1:] {
		if bytes.HasPrefix(piece, []byte("--")) {
			return strings.Join(append(out, "--"+printable(mark)+"--"), "\r\n"), nil
		}
		head, inner, found := bytes.Cut(bytes.TrimLeft(piece, "\r\n"), []byte("\r\n\r\n"))
		if !found || !utf8.Valid(head) {
			return "", errParts
		}
		headers := map[string]string{}
		for line := range strings.SplitSeq(string(head), "\r\n") {
			key, value, _ := strings.Cut(line, ":")
			headers[strings.TrimSpace(key)] = strings.TrimSpace(value)
		}
		name := ""
		if m := partName.FindStringSubmatch(header(headers, "Content-Disposition")); m != nil {
			name = m[1] + m[2]
		}
		kind := header(headers, "Content-Type")
		if kind == "" {
			kind = "text/plain"
		}
		var seen string
		switch {
		case name != "" && v.show[plain(name)] && len(inner) > 0:
			seen = printable(string(inner))
		case name != "" && v.secret(name) && len(inner) > 0:
			seen = v.hide(name)
		default:
			shown, why := v.Body(inner, map[string]string{"Content-Type": kind}, false)
			if why != "" {
				shown = "(not shown: " + why + ")"
			}
			seen = shown
		}
		lines := []string{"--" + printable(mark)}
		shown := v.Headers(headers)
		for _, key := range slices.Sorted(maps.Keys(shown)) {
			lines = append(lines, key+": "+shown[key])
		}
		out = append(out, strings.Join(lines, "\r\n")+"\r\n\r\n"+seen)
	}
	return "", errParts
}

func steers(text string) bool {
	return strings.ContainsFunc(text, func(r rune) bool { return r != '\t' && r != '\n' && r != '\r' && unicode.IsControl(r) })
}

// Body is what may be shown of a body, or why it is not shown.
func (v *Veil) Body(body []byte, headers map[string]string, cut bool) (shown, why string) {
	if len(body) == 0 {
		return "", ""
	}
	said := header(headers, "Content-Type")
	kind := strings.ToLower(strings.TrimSpace(strings.SplitN(said, ";", 2)[0]))
	size := fmt.Sprintf("%d bytes", len(body))
	named := kind
	if named == "" {
		named = "unknown kind"
	}
	named = printable(named)
	if v.show["body"] && utf8.Valid(body) {
		return printable(string(body)), ""
	}
	if cut {
		return "", "only its beginning was kept, so it cannot be taken apart, " + size + " of it"
	}
	if strings.HasPrefix(kind, "multipart/") {
		if m := boundary.FindStringSubmatch(said); m != nil {
			if seen, err := v.multipart(body, m[1]); err == nil {
				return seen, ""
			}
		}
		return "", "a multipart body that cannot be taken apart, " + size
	}
	if !utf8.Valid(body) || steers(string(body)) {
		return "", named + ", not text, " + size
	}
	text := string(body)
	if start := strings.TrimLeft(text, "\ufeff \t\r\n"); strings.HasPrefix(start, "{") || strings.HasPrefix(start, "[") || strings.Contains(kind, "json") {
		if seen, err := v.json(strings.TrimPrefix(text, "\ufeff")); err == nil {
			return seen, ""
		}
		if seen, ok := v.jsonLines(text); ok {
			return seen, ""
		}
		if strings.Contains(kind, "json") {
			return "", "it says it is JSON and cannot be read as such, " + size
		}
	}
	switch {
	case formBody.MatchString(strings.TrimSpace(text)):
		return v.form(text), ""
	case kind == "application/x-www-form-urlencoded":
		return "", "it says it is a form and cannot be read as one, " + size
	case strings.Contains(kind, "xml") || strings.Contains(kind, "html") || looksHTML.MatchString(text):
		return v.markup(text), ""
	case strings.HasPrefix(kind, "text/") || strings.Contains(kind, "javascript") || strings.Contains(kind, "graphql") || strings.Contains(kind, "yaml"):
		return v.Text(text), ""
	case kind == "":
		return "", "it does not say what kind it is, " + size
	}
	return "", named + ", " + size
}

// jsonLines is a body with one JSON value on each line.
func (v *Veil) jsonLines(text string) (string, bool) {
	lines := strings.Split(text, "\n")
	for i, line := range lines {
		if strings.TrimSpace(line) == "" {
			continue
		}
		seen, err := v.json(line)
		if err != nil {
			return "", false
		}
		lines[i] = seen
	}
	return strings.Join(lines, "\n"), true
}
