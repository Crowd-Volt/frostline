package logs

import (
	"bytes"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/domain/lazyre"
	"frostline/domain/observe"
	"frostline/domain/redact"
)

// A row of the JS console log is one JSON object. `logs` names its level, redacts its message, and for exceptions gives the error
// name and the first JS stack frames as 'method (file:line:column)'. Python's js_log_line.

// levelNames are the RCTLogLevel numbers; a row with none gets the level of its kind. An exception is an error (fatal ones fatal),
// an HTTP failure a warning.
var levelNames = map[int64]string{0: "trace", 1: "info", 2: "warn", 3: "error", 4: "fatal"}

var kindLevels = map[string]int64{"js-error": 3, "js-exception": 3, "soft-exception": 3, "http-failure": 2}

// Level is the rank a --level asks for, or false for a name that is none.
func Level(name string) (int64, bool) {
	for rank, n := range levelNames {
		if n == name {
			return rank, true
		}
	}
	return 0, false
}

const (
	messageMax   = 2000
	componentMax = 600
	stackFrames  = 12
	fileTail     = 120
)

var methodName = lazyre.New(`^[A-Z]{1,16}$`)

// Row is one console row as it was written, with the keys a line shows.
type Row struct {
	T         json.RawMessage `json:"t"`
	Level     json.RawMessage `json:"level"`
	Kind      json.RawMessage `json:"kind"`
	Fatal     json.RawMessage `json:"fatal"`
	Message   json.RawMessage `json:"message"`
	URL       json.RawMessage `json:"url"`
	Method    json.RawMessage `json:"method"`
	Name      json.RawMessage `json:"name"`
	Stack     json.RawMessage `json:"stack"`
	Component json.RawMessage `json:"component_stack"`
}

// Line is a row as `logs` shows it, its keys in the order Python builds them.
type Line struct {
	Fields  []Field
	TimeRaw json.RawMessage
}

// Field is one key of a line.
type Field struct {
	Key   string
	Value json.RawMessage
}

// Rank is the level number a line's level name stands for (-1 when it has none, or its number names no level), for --level.
func (l *Line) Rank() int64 {
	raw, _ := l.field("level")
	if name, ok := text(raw); ok {
		if rank, known := Level(name); known {
			return rank
		}
	}
	return -1
}

// field is the JSON value a line holds under key.
func (l *Line) field(key string) (json.RawMessage, bool) {
	for _, f := range l.Fields {
		if f.Key == key {
			return f.Value, true
		}
	}
	return nil, false
}

// Matches is js_log_matches: the pattern is found in the message, or in "METHOD URL" of the request the row names.
func (l *Line) Matches(rx *regexp.Regexp) bool {
	message, _ := l.field("message")
	var text string
	_ = json.Unmarshal(message, &text)
	if rx.MatchString(text) {
		return true
	}
	var parts []string
	for _, key := range []string{"method", "url"} {
		if raw, ok := l.field(key); ok {
			var s string
			_ = json.Unmarshal(raw, &s)
			parts = append(parts, s)
		}
	}
	return len(parts) != 0 && rx.MatchString(strings.Join(parts, " "))
}

func truthy(raw json.RawMessage) bool {
	s := strings.TrimSpace(string(raw))
	switch s {
	case "", "null", "false", "0", `""`, "[]", "{}", "0.0":
		return false
	}
	return true
}

func text(raw json.RawMessage) (string, bool) {
	var s string
	if t := bytes.TrimSpace(raw); len(t) == 0 || t[0] != '"' || json.Unmarshal(t, &s) != nil {
		return "", false
	}
	return s, true
}

// clip is Python's s[:n] on code points.
func clip(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

func tail(s string, n int) string {
	runes := []rune(s)
	if len(runes) <= n {
		return s
	}
	return string(runes[len(runes)-n:])
}

// consoleText is one string of a console row as it is shown: its first ScrubMax bytes with key blocks collapsed and the known secrets
// hidden, through the console's own token filter and then the whole scrubber (every shape, e-mail and public IP addresses). A caller
// cuts what comes back, so no cut leaves the start of a secret.
//
// The order matters. The console filter reads the text as it was written, so it hides all it did before; a known secret is hidden
// with the rest of the token it stands in, so what is left of a token is never too short for a shape to see.
func consoleText(s string, secrets [][]byte) string {
	more := len(s) > ScrubMax
	if more {
		s = s[:ScrubMax]
	}
	if strings.Contains(s, "PRIVATE KEY") {
		s = strings.Join(redact.CollapsePEM(SplitLines(s), false), "\n")
	}
	// collapsing never makes a text much longer, so nothing more is cut here
	return string(redact.Cut([]byte(s), more, 2*ScrubMax, 2*ScrubMax, func(b []byte) []byte {
		text := redact.JSRedact(redact.DecodeReplace(redact.HideTokens(b, secrets)))
		return redact.Scrub([]byte(text), nil, true)
	}))
}

// consoleValue is a field of a row that is shown as it was written, with every string in it as consoleText shows it.
func consoleValue(raw json.RawMessage, secrets [][]byte) json.RawMessage {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || trimmed[0] != '"' && trimmed[0] != '{' && trimmed[0] != '[' {
		return raw // a number, true, false or null
	}
	decoder := json.NewDecoder(bytes.NewReader(trimmed))
	decoder.UseNumber()
	var value any
	if decoder.Decode(&value) != nil {
		return json.RawMessage("null")
	}
	changed := false
	var walk func(any) any
	clean := func(s string) string {
		out := consoleText(s, secrets)
		changed = changed || out != s
		return out
	}
	walk = func(v any) any {
		switch v := v.(type) {
		case string:
			return clean(v)
		case []any:
			for i := range v {
				v[i] = walk(v[i])
			}
		case map[string]any:
			out := make(map[string]any, len(v))
			for key, item := range v {
				out[clean(key)] = walk(item)
			}
			return out
		}
		return v
	}
	value = walk(value)
	if !changed {
		return raw
	}
	out, err := json.Marshal(value)
	if err != nil {
		return json.RawMessage("null")
	}
	return out
}

// JSLine shapes a console row. Every string it returns is scrubbed, of the known secrets too, before it is cut.
func JSLine(row *Row, secrets [][]byte) *Line {
	level := rowLevel(row)
	kind, _ := text(row.Kind)
	if truthy(row.Fatal) && (kind == "js-error" || kind == "js-exception") {
		level = int64(4)
	}
	line := &Line{TimeRaw: row.T}
	if l, ok := level.(int64); ok {
		if name, known := levelNames[l]; known {
			level = name
		}
	}
	message, _ := text(row.Message)
	add := func(key string, value any) {
		raw, _ := json.Marshal(value)
		line.Fields = append(line.Fields, Field{Key: key, Value: raw})
	}
	timeRaw := row.T
	if len(timeRaw) == 0 {
		timeRaw = json.RawMessage("null")
	}
	line.Fields = append(line.Fields, Field{Key: "t", Value: consoleValue(timeRaw, secrets)})
	switch l := level.(type) {
	case string:
		add("level", l)
	case int64:
		add("level", l)
	default:
		add("level", nil)
	}
	if len(row.Kind) == 0 {
		add("kind", nil)
	} else {
		line.Fields = append(line.Fields, Field{Key: "kind", Value: consoleValue(row.Kind, secrets)})
	}
	add("message", clip(consoleText(message, secrets), messageMax))
	if kind == "http-failure" {
		if endpoint, ok := Endpoint(row.URL, secrets); ok {
			add("url", endpoint)
			if method, isText := text(row.Method); isText && methodName.MatchString(method) {
				add("method", method)
			}
		}
	}
	if truthy(row.Name) {
		line.Fields = append(line.Fields, Field{Key: "name", Value: consoleValue(row.Name, secrets)})
	}
	var frames []json.RawMessage
	if json.Unmarshal(row.Stack, &frames) == nil && len(frames) != 0 {
		out := []string{}
		for _, raw := range frames[:min(len(frames), stackFrames)] {
			var frame map[string]json.RawMessage
			if json.Unmarshal(raw, &frame) != nil {
				continue
			}
			out = append(out, consoleText(field(frame["methodName"], "?"), secrets)+" ("+fileName(frame["file"], secrets)+":"+
				consoleText(present(frame["lineNumber"], "?"), secrets)+":"+consoleText(present(frame["column"], "?"), secrets)+")")
		}
		add("stack", out)
	}
	if truthy(row.Component) {
		component, _ := text(row.Component)
		add("component_stack", clip(consoleText(component, secrets), componentMax))
	}
	return line
}

func rowLevel(row *Row) any {
	var number json.Number
	dec := json.NewDecoder(bytes.NewReader(row.Level))
	dec.UseNumber()
	if len(row.Level) != 0 && dec.Decode(&number) == nil {
		if n, err := number.Int64(); err == nil && !strings.ContainsAny(number.String(), ".eE") {
			return n
		}
	}
	switch strings.TrimSpace(string(row.Level)) {
	case "true": // a bool is an int in Python
		return int64(1)
	case "false":
		return int64(0)
	}
	kind, _ := text(row.Kind)
	if level, known := kindLevels[kind]; known {
		return level
	}
	return nil
}

// pyStr is Python's str() of a JSON value: a string as it is, None, True and False, an integer as written and a float as its repr.
func pyStr(raw json.RawMessage) string {
	if s, ok := text(raw); ok {
		return s
	}
	switch t := strings.TrimSpace(string(raw)); t {
	case "null":
		return "None"
	case "true":
		return "True"
	case "false":
		return "False"
	default:
		if strings.ContainsAny(t, ".eE") {
			if f, err := strconv.ParseFloat(t, 64); err == nil {
				out, _ := observe.PyFloat(f).MarshalJSON()
				return string(out)
			}
		}
		return t
	}
}

// field is a frame's value `f.get(key) or fallback`.
func field(raw json.RawMessage, fallback string) string {
	if !truthy(raw) {
		return fallback
	}
	return pyStr(raw)
}

// present is `f.get(key, fallback)`: a missing key gives the fallback, a null one gives "None".
func present(raw json.RawMessage, fallback string) string {
	if len(raw) == 0 {
		return fallback
	}
	return pyStr(raw)
}

// bundleOptions is where the options of a Metro bundle begin in a frame's file as Hermes writes it: ".../index.ts.bundle//&platform=ios&dev=true".
// They are longer than what is kept of a name, so the name itself would be lost.
const bundleOptions = ".bundle//&"

// fileName is the file of a frame, scrubbed, then cut before a bundle's options or at its last "?", and to its last 120 characters.
func fileName(raw json.RawMessage, secrets [][]byte) string {
	s := consoleText(field(raw, "?"), secrets)
	if i := strings.Index(s, bundleOptions); i >= 0 {
		return tail(s[:i+len(".bundle")], fileTail)
	}
	if i := strings.LastIndex(s, "?"); i >= 0 {
		s = s[:i]
	}
	return tail(s, fileTail)
}

// Endpoint is an HTTP failure's URL as the line shows it: scheme, host and path, with no credentials, query or fragment, scrubbed.
func Endpoint(raw json.RawMessage, secrets [][]byte) (string, bool) {
	url, ok := text(raw)
	if !ok || len(url) > ScrubMax {
		return "", false
	}
	for _, r := range url {
		if r < 32 || r == 127 {
			return "", false
		}
	}
	url = strings.TrimLeft(url, "\x00 \t\n\v\f\r\x01\x02\x03\x04\x05\x06\x07\x08\x0e\x0f\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f")
	scheme := ""
	if i := strings.IndexByte(url, ':'); i > 0 && url[0] < utf8.RuneSelf && unicode.IsLetter(rune(url[0])) {
		valid := true
		for _, c := range url[:i] {
			if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '+' && c != '-' && c != '.' {
				valid = false
				break
			}
		}
		if valid {
			scheme, url = strings.ToLower(url[:i]), url[i+1:]
		}
	}
	netloc, path := "", url
	if strings.HasPrefix(url, "//") {
		end := len(url)
		for _, c := range "/?#" {
			if i := strings.IndexRune(url[2:], c); i >= 0 && i+2 < end {
				end = i + 2
			}
		}
		netloc, path = url[2:end], url[end:]
	}
	if (strings.Contains(netloc, "[") && !strings.Contains(netloc, "]")) || (strings.Contains(netloc, "]") && !strings.Contains(netloc, "[")) {
		return "", false
	}
	if i := strings.IndexByte(path, '#'); i >= 0 {
		path = path[:i]
	}
	if i := strings.IndexByte(path, '?'); i >= 0 {
		path = path[:i]
	}
	authority := netloc[strings.LastIndexByte(netloc, '@')+1:]
	if (scheme != "http" && scheme != "https") || authority == "" {
		return "", false
	}
	endpoint := scheme + "://" + authority + path
	scrubbed := redact.Scrub([]byte(endpoint), secrets, false)
	return redact.JSRedact(redact.DecodeReplace(scrubbed)), true
}

// MarshalJSON writes the line's keys in the order they were built.
func (l *Line) MarshalJSON() ([]byte, error) {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, f := range l.Fields {
		if i != 0 {
			out.WriteByte(',')
		}
		key, _ := json.Marshal(f.Key)
		out.Write(key)
		out.WriteByte(':')
		out.Write(f.Value)
	}
	out.WriteByte('}')
	return out.Bytes(), nil
}
