package mcpinstall

import (
	"bytes"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// Codex keeps servers in config.toml as [mcp_servers.NAME] tables. The module has no TOML library, and one would rewrite
// the user's comments and order anyway, so this reads only the file's structure: where each table header and each
// "key = value" starts and ends. Each line is checked against TOML 1.0's syntax (not for a key or table written twice),
// and a file with a line that fails is left alone. Only the lines of the frostline tables change. A file that defines the
// server any other way (dotted keys, an inline table) is left alone too and the user is told to add the entry by hand.
const (
	codexTable = "mcp_servers"
	// codexToolTimeout is how long Codex waits for one tool call. Its default is 60 s; execute runs up to 600 s.
	codexToolTimeout = "660"
	maxTOMLDepth     = 128
)

// codexKept are the keys of an existing [mcp_servers.frostline] table that are the user's settings, not the way to reach
// the server: their lines are kept.
var codexKept = []string{"startup_timeout_sec", "startup_timeout_ms", "tool_timeout_sec", "enabled", "required",
	"enabled_tools", "disabled_tools", "default_tools_approval_mode"}

type statement struct {
	keys       []string // a header's path, or a key/value's key
	start, end int      // whole lines; end is after the newline
	header     bool
	array      bool // a [[header]]
}

type tomlReader struct {
	data []byte
	at   int
}

func (r *tomlReader) peek(prefix string) bool { return bytes.HasPrefix(r.data[r.at:], []byte(prefix)) }

func (r *tomlReader) blanks() {
	for r.at < len(r.data) && (r.data[r.at] == ' ' || r.data[r.at] == '\t') {
		r.at++
	}
}

// control is a byte that TOML allows in no string and no comment, tabs and line ends aside.
func control(c byte) bool { return c < 0x20 && c != '\t' || c == 0x7f }

// comment takes the comment that starts here, without the line end.
func (r *tomlReader) comment() error {
	for r.at < len(r.data) && r.data[r.at] != '\n' && !r.peek("\r\n") {
		if control(r.data[r.at]) {
			return errors.New("has a control character in a comment")
		}
		r.at++
	}
	return nil
}

// lineEnd takes what may follow a statement on its line: blanks, a comment, the newline.
func (r *tomlReader) lineEnd() error {
	r.blanks()
	if r.at < len(r.data) && r.data[r.at] == '#' {
		if err := r.comment(); err != nil {
			return err
		}
	}
	if r.peek("\r\n") {
		r.at++
	}
	switch {
	case r.at >= len(r.data):
		return nil
	case r.data[r.at] == '\n':
		r.at++
		return nil
	default:
		return errors.New("has text after a statement")
	}
}

// gap takes what may stand between the parts of an array: blanks, comments and line ends.
func (r *tomlReader) gap() error {
	for {
		r.blanks()
		switch {
		case r.peek("#"):
			if err := r.comment(); err != nil {
				return err
			}
		case r.peek("\n"):
			r.at++
		case r.peek("\r\n"):
			r.at += 2
		default:
			return nil
		}
	}
}

// quoted takes the string that starts here, of any of TOML's four kinds, and returns its raw body.
func (r *tomlReader) quoted() (string, error) {
	quote := string(r.data[r.at])
	basic := quote == `"`
	if triple := strings.Repeat(quote, 3); r.peek(triple) {
		quote = triple
	}
	multi := len(quote) == 3
	r.at += len(quote)
	from := r.at
	for r.at < len(r.data) {
		switch c := r.data[r.at]; {
		case basic && c == '\\':
			if err := r.escape(multi); err != nil {
				return "", err
			}
		case r.peek(quote):
			body := string(r.data[from:r.at])
			r.at += len(quote)
			// a multi-line string may end in one or two more of its quotes
			for more := 0; multi && more < 2 && r.at < len(r.data) && r.data[r.at] == quote[0]; more++ {
				r.at++
			}
			return body, nil
		case multi && c == '\n':
			r.at++
		case multi && r.peek("\r\n"):
			r.at += 2
		case c == '\n' || c == '\r':
			return "", errors.New("has a string that is not closed")
		case control(c):
			return "", errors.New("has a control character in a string")
		default:
			r.at++
		}
	}
	return "", errors.New("has a string that is not closed")
}

// escape takes the backslash sequence that starts here in a basic string.
func (r *tomlReader) escape(multi bool) error {
	bad := errors.New("has a string with an escape TOML does not know")
	rest := r.data[r.at+1:]
	if len(rest) == 0 {
		return bad
	}
	digits := 0
	switch rest[0] {
	case 'b', 't', 'n', 'f', 'r', '"', '\\':
		r.at += 2
		return nil
	case 'u':
		digits = 4
	case 'U':
		digits = 8
	default:
		// in a multi-line string a backslash that ends its line joins it to the next
		after := bytes.TrimLeft(rest, " \t")
		if multi && (bytes.HasPrefix(after, []byte("\n")) || bytes.HasPrefix(after, []byte("\r\n"))) {
			r.at++
			return nil
		}
		return bad
	}
	if len(rest) < 1+digits {
		return bad
	}
	code, err := strconv.ParseUint(string(rest[1:1+digits]), 16, 32)
	if err != nil || code > utf8.MaxRune || !utf8.ValidRune(rune(code)) {
		return bad
	}
	r.at += 2 + digits
	return nil
}

// key takes a dotted key: bare or quoted parts.
func (r *tomlReader) key() ([]string, error) {
	var parts []string
	for {
		r.blanks()
		if r.at >= len(r.data) {
			return nil, errors.New("ends in a key")
		}
		switch c := r.data[r.at]; c {
		case '"', '\'':
			if r.peek(`"""`) || r.peek("'''") {
				return nil, errors.New("has a multi-line string as a key")
			}
			body, err := r.quoted()
			if err != nil {
				return nil, err
			}
			if c == '"' && strings.Contains(body, `\`) {
				if body, err = strconv.Unquote(`"` + body + `"`); err != nil {
					return nil, errors.New("has a key this command cannot read")
				}
			}
			parts = append(parts, body)
		default:
			from := r.at
			for r.at < len(r.data) && bareKeyByte(r.data[r.at]) {
				r.at++
			}
			if from == r.at {
				return nil, errors.New("has a line that is neither a table nor a key")
			}
			parts = append(parts, string(r.data[from:r.at]))
		}
		r.blanks()
		if r.at >= len(r.data) || r.data[r.at] != '.' {
			return parts, nil
		}
		r.at++
	}
}

func bareKeyByte(c byte) bool {
	return c == '_' || c == '-' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9'
}

// keyValue takes `key = value`, where depth counts the arrays and inline tables around it.
func (r *tomlReader) keyValue(depth int) ([]string, error) {
	keys, err := r.key()
	if err != nil {
		return nil, err
	}
	if !r.peek("=") {
		return nil, errors.New("has a key without =")
	}
	r.at++
	r.blanks()
	return keys, r.value(depth)
}

// value takes one value. Arrays and multi-line strings may span lines; an inline table may not.
func (r *tomlReader) value(depth int) error {
	if depth > maxTOMLDepth {
		return errors.New("nests values too deep")
	}
	if r.at >= len(r.data) {
		return errors.New("ends where a value belongs")
	}
	switch r.data[r.at] {
	case '"', '\'':
		_, err := r.quoted()
		return err
	case '[':
		return r.array(depth + 1)
	case '{':
		return r.inlineTable(depth + 1)
	default:
		return r.scalar()
	}
}

func (r *tomlReader) array(depth int) error {
	r.at++
	for {
		if err := r.gap(); err != nil {
			return err
		}
		if r.peek("]") { // empty, or after a trailing comma
			r.at++
			return nil
		}
		if err := r.value(depth); err != nil {
			return err
		}
		if err := r.gap(); err != nil {
			return err
		}
		switch {
		case r.peek(","):
			r.at++
		case !r.peek("]"):
			return errors.New("has an array whose values are not separated by commas, or that is not closed")
		}
	}
}

func (r *tomlReader) inlineTable(depth int) error {
	r.at++
	r.blanks()
	if r.peek("}") {
		r.at++
		return nil
	}
	for {
		if _, err := r.keyValue(depth); err != nil {
			return err
		}
		r.blanks()
		switch {
		case r.peek(","):
			r.at++
		case r.peek("}"):
			r.at++
			return nil
		default:
			return errors.New("has an inline table that is not closed on its line")
		}
	}
}

var (
	// tomlScalar is a boolean or a number.
	tomlScalar = regexp.MustCompile(`^(true|false|[+-]?(inf|nan)|0x[0-9A-Fa-f](_?[0-9A-Fa-f])*|0o[0-7](_?[0-7])*|0b[01](_?[01])*|` +
		`[+-]?(0|[1-9](_?[0-9])*)(\.[0-9](_?[0-9])*)?([eE][+-]?[0-9](_?[0-9])*)?)$`)
	// tomlTime is a date, a time, or both with or without an offset; its groups are the date and the time.
	tomlTime = regexp.MustCompile(`^(?:(\d{4}-\d\d-\d\d)(?:[Tt ](\d\d:\d\d:\d\d)(?:\.\d+)?(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)?)?|` +
		`(\d\d:\d\d:\d\d)(?:\.\d+)?)$`)
	tomlDate  = regexp.MustCompile(`^\d{4}-\d\d-\d\d$`)
	tomlHours = regexp.MustCompile(`^ \d\d:`)
)

// scalar takes a value that has no quotes or brackets: a boolean, a number, a date or a time.
func (r *tomlReader) scalar() error {
	word := func() {
		for r.at < len(r.data) && !strings.ContainsRune(" \t\r\n,]}#", rune(r.data[r.at])) {
			r.at++
		}
	}
	from := r.at
	word()
	// a date and its time may have a space between them
	if tomlDate.Match(r.data[from:r.at]) && tomlHours.Match(r.data[r.at:]) {
		r.at++
		word()
	}
	text := string(r.data[from:r.at])
	if tomlScalar.MatchString(text) {
		return nil
	}
	if parts := tomlTime.FindStringSubmatch(text); parts != nil {
		valid := true
		for i, layout := range []string{time.DateOnly, time.TimeOnly, time.TimeOnly} {
			if parts[i+1] != "" {
				_, err := time.Parse(layout, parts[i+1])
				valid = valid && err == nil
			}
		}
		if valid {
			return nil
		}
	}
	return errors.New("has a value that is not TOML")
}

// atLine names the line a refused statement starts on.
func atLine(data []byte, at int, err error) error {
	return fmt.Errorf("%w (the statement on line %d)", err, 1+bytes.Count(data[:at], []byte("\n")))
}

func statements(data []byte) ([]statement, error) {
	r := &tomlReader{data: data}
	var found []statement
	for r.at < len(r.data) {
		start := r.at
		r.blanks()
		if r.at >= len(r.data) || r.data[r.at] == '#' || r.data[r.at] == '\n' || r.peek("\r\n") {
			if err := r.lineEnd(); err != nil {
				return nil, atLine(data, start, err)
			}
			continue
		}
		s := statement{start: start}
		var err error
		if r.data[r.at] == '[' {
			s.header, s.array = true, r.peek("[[")
			closing := "]"
			if s.array {
				closing = "]]"
			}
			r.at += len(closing)
			if s.keys, err = r.key(); err != nil {
				return nil, atLine(data, start, err)
			}
			if !r.peek(closing) {
				return nil, atLine(data, start, errors.New("has a table header that is not closed"))
			}
			r.at += len(closing)
		} else if s.keys, err = r.keyValue(0); err != nil {
			return nil, atLine(data, start, err)
		}
		if err := r.lineEnd(); err != nil {
			return nil, atLine(data, start, err)
		}
		s.end = r.at
		found = append(found, s)
	}
	return found, nil
}

// block is one of the server's tables: its header and keys, without the blank lines and comments after the last one.
type block struct {
	path       []string
	keys       []statement
	start, end int
}

// serverBlocks are the tables that are the frostline server's. A definition of it outside them is an error.
func serverBlocks(found []statement) ([]block, error) {
	ours := []string{codexTable, serverName}
	inOurs := func(path []string) bool { return len(path) >= len(ours) && slices.Equal(path[:len(ours)], ours) }
	blocks := []block{}
	var table []string
	current, mains := -1, 0
	for _, s := range found {
		if s.header {
			table, current = s.keys, -1
			if s.array && (inOurs(table) || slices.Equal(table, ours[:1])) {
				return nil, errors.New("makes " + strings.Join(table, ".") + " a list")
			}
			if inOurs(table) {
				if len(table) == len(ours) {
					mains++
				}
				blocks = append(blocks, block{path: table, start: s.start, end: s.end})
				current = len(blocks) - 1
			}
			continue
		}
		if current >= 0 {
			blocks[current].keys = append(blocks[current].keys, s)
			blocks[current].end = s.end
			continue
		}
		full := slices.Concat(table, s.keys)
		if inOurs(full) || slices.Equal(full, ours[:1]) {
			return nil, fmt.Errorf("defines %s as a key (%s), not as a [%s] table", strings.Join(ours, "."), strings.Join(s.keys, "."), strings.Join(ours, "."))
		}
	}
	if mains > 1 {
		return nil, fmt.Errorf("has two [%s] tables", strings.Join(ours, "."))
	}
	return blocks, nil
}

// usersSetting is a key of the server's table that is the user's own: a setting, or a per-tool one written as a dotted key.
func usersSetting(keys []string) bool {
	return len(keys) == 1 && slices.Contains(codexKept, keys[0]) || len(keys) > 1 && keys[0] == "tools"
}

// editTOML returns data with the [mcp_servers.frostline] table set, with the entry's old and new lines for the diff. The
// user's settings of the server (codexKept, and its per-tool tables) are kept.
func editTOML(data []byte, want *entry) (change, error) {
	if !utf8.Valid(data) {
		return change{}, errors.New("is not UTF-8")
	}
	found, err := statements(data)
	if err != nil {
		return change{}, err
	}
	blocks, err := serverBlocks(found)
	if err != nil {
		return change{}, err
	}
	newline := "\n"
	if bytes.Contains(data, []byte("\r\n")) {
		newline = "\r\n"
	}
	var kept, subtables []string
	timeoutSet := false
	for _, b := range blocks {
		switch {
		case len(b.path) == 2:
			for _, s := range b.keys {
				if usersSetting(s.keys) {
					kept = append(kept, strings.TrimRight(string(data[s.start:s.end]), "\r\n"))
					timeoutSet = timeoutSet || s.keys[0] == "tool_timeout_sec"
				}
			}
		case b.path[2] == "tools":
			subtables = append(subtables, strings.TrimRight(string(data[b.start:b.end]), "\r\n"))
		}
	}
	if !timeoutSet {
		kept = append(kept, "tool_timeout_sec = "+codexToolTimeout)
	}
	lines := []string{"[" + codexTable + "." + serverName + "]", "command = " + quoteTOML(want.command), "args = " + arrayTOML(want.args)}
	if dir := want.env[configEnv]; dir != "" {
		lines = append(lines, "env = { "+configEnv+" = "+quoteTOML(dir)+" }")
	}
	text := strings.Join(slices.Concat(lines, kept), newline)
	for _, table := range subtables {
		text += newline + newline + table
	}
	if len(blocks) == 0 {
		out := bytes.TrimRight(data, "\r\n")
		if len(out) > 0 {
			out = slices.Concat(out, []byte(newline+newline))
		}
		return change{data: slices.Concat(out, []byte(text+newline)), added: text}, nil
	}
	var old []string
	for _, b := range blocks {
		old = append(old, strings.TrimRight(string(data[b.start:b.end]), "\r\n"))
	}
	if len(blocks) == 1+len(subtables) && strings.Join(old, newline+newline) == text {
		return change{data: data, unchanged: true}, nil
	}
	// The new text takes the first table's place; the others go, with the blank line that led to each.
	out := slices.Clone(data[:blocks[0].start])
	out = append(out, text+newline...)
	from := blocks[0].end
	for _, b := range blocks[1:] {
		between := data[from:b.start]
		if len(bytes.TrimSpace(between)) > 0 {
			out = append(out, between...)
		}
		from = b.end
	}
	out = append(out, data[from:]...)
	return change{data: out, removed: hideTOML(data, blocks), added: text}, nil
}

// hideTOML is the old tables for the diff, with every value that this command or the user's settings did not need to show
// replaced: they may hold keys, and a diff ends up in terminals and agent transcripts.
func hideTOML(data []byte, blocks []block) string {
	var out []string
	for i, b := range blocks {
		if i > 0 {
			out = append(out, "")
		}
		out = append(out, "["+strings.Join(b.path, ".")+"]")
		for _, s := range b.keys {
			var shown bool
			switch {
			case len(b.path) == 2:
				shown = usersSetting(s.keys) || len(s.keys) == 1 && (s.keys[0] == "command" || s.keys[0] == "args")
			case b.path[2] == "tools":
				shown = true
			case b.path[2] == "env":
				shown = slices.Equal(s.keys, []string{configEnv})
			}
			if shown {
				out = append(out, strings.Split(strings.TrimRight(string(data[s.start:s.end]), "\r\n"), "\n")...)
				continue
			}
			out = append(out, strings.Join(s.keys, ".")+` = "`+hidden+`"`)
		}
	}
	return strings.Join(out, "\n")
}

// quoteTOML is a TOML basic string.
func quoteTOML(s string) string {
	var out strings.Builder
	out.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"' || r == '\\':
			out.WriteByte('\\')
			out.WriteRune(r)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\t':
			out.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&out, `\u%04X`, r)
		default:
			out.WriteRune(r)
		}
	}
	out.WriteByte('"')
	return out.String()
}

func arrayTOML(values []string) string {
	quoted := make([]string, len(values))
	for i, v := range values {
		quoted[i] = quoteTOML(v)
	}
	return "[" + strings.Join(quoted, ", ") + "]"
}
