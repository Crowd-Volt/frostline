package agentdevice

import (
	"strconv"
	"strings"
	"unicode/utf16"
)

// A selector names a node by what it shows: terms that must all hold (role=button label="Log in" visible), and alternatives
// after ||, tried in order. This is the grammar agent-device clients write, in a parser of our own.

// selectorKeys says of each key a term may have whether it is a yes-or-no one (visible, visible=false) or takes text.
var selectorKeys = map[string]bool{"id": false, "role": false, "text": false, "label": false, "value": false,
	"visible": true, "hidden": true, "editable": true, "selected": true, "checked": true, "focused": true, "enabled": true, "hittable": true}

// unreadKeys are keys of the grammar whose fact a Frostline row does not carry: refused, never answered with a guess.
var unreadKeys = map[string]string{"appname": "an app's name per element", "windowtitle": "window titles"}

const selectorForm = `a selector is key=value terms, such as label="Log in" or role=button id=submit, with || between alternatives`

// term is one condition of a selector.
type term struct {
	key  string
	text string
	yes  bool
}

// selector is a parsed expression: its alternatives, each a list of terms.
type selector struct {
	raw  string
	alts [][]term
}

func badSelector(why string) *rpcError {
	return &rpcError{Code: codeInvalidArgs, Reason: "invalid_selector", Message: why, Hint: selectorForm}
}

// parseSelector reads an expression. Quotes of either kind hold spaces, = and ||; a backslash in them escapes.
func parseSelector(raw string) (selector, *rpcError) {
	s := selector{raw: strings.TrimSpace(raw)}
	parts, closed := selectorTokens(s.raw)
	if !closed {
		return s, badSelector("the selector has an unclosed quote")
	}
	terms := []term{}
	for _, part := range append(parts, "||") {
		if part == "||" {
			if len(terms) == 0 {
				return s, badSelector("the selector has an empty part")
			}
			s.alts, terms = append(s.alts, terms), []term{}
			continue
		}
		t, refused := parseTerm(part)
		if refused != nil {
			return s, refused
		}
		terms = append(terms, t)
	}
	return s, nil
}

// selectorTokens splits an expression at spaces and || outside quotes; closed is false when a quote never ends.
func selectorTokens(raw string) (tokens []string, closed bool) {
	var b strings.Builder
	flush := func() {
		if b.Len() > 0 {
			tokens = append(tokens, b.String())
			b.Reset()
		}
	}
	var quote byte
	for i := 0; i < len(raw); i++ {
		c := raw[i]
		switch {
		case quote != 0:
			b.WriteByte(c)
			if c == '\\' && i+1 < len(raw) {
				i++
				b.WriteByte(raw[i])
			} else if c == quote {
				quote = 0
			}
		case c == '"' || c == '\'':
			quote = c
			b.WriteByte(c)
		case c == ' ' || c == '\t' || c == '\n' || c == '\r':
			flush()
		case c == '|' && i+1 < len(raw) && raw[i+1] == '|':
			flush()
			tokens = append(tokens, "||")
			i++
		default:
			b.WriteByte(c)
		}
	}
	flush()
	return tokens, quote == 0
}

func parseTerm(token string) (term, *rpcError) {
	key, value, given := strings.Cut(token, "=")
	key = strings.ToLower(key)
	if what, unread := unreadKeys[key]; unread {
		return term{}, &rpcError{Code: codeUnsupported, Reason: "selector_key_unsupported", Keys: []string{key},
			Message: "frostline agent-device does not read " + what + ", so " + key + "= cannot be answered"}
	}
	yesNo, known := selectorKeys[key]
	switch {
	case !known:
		return term{}, badSelector(strconv.Quote(clip(key, 40)) + " is not a selector key")
	case !given && yesNo:
		return term{key: key, yes: true}, nil
	case value == "":
		return term{}, badSelector(key + "= needs a value")
	}
	value = unquoteValue(value)
	if !yesNo {
		return term{key: key, text: value}, nil
	}
	switch strings.ToLower(value) {
	case "true":
		return term{key: key, yes: true}, nil
	case "false":
		return term{key: key}, nil
	}
	return term{}, badSelector(key + "= is true or false")
}

// unquoteValue takes the quotes off a value and reads its escapes as JSON writes them; an escape JSON has not stays as it is.
func unquoteValue(v string) string {
	if len(v) < 2 || v[0] != v[len(v)-1] || v[0] != '"' && v[0] != '\'' {
		return v
	}
	v = v[1 : len(v)-1]
	var b strings.Builder
	for i := 0; i < len(v); i++ {
		if v[i] != '\\' || i+1 == len(v) {
			b.WriteByte(v[i])
			continue
		}
		i++
		if at := strings.IndexByte(`bfnrt"'\/`, v[i]); at >= 0 {
			b.WriteByte("\b\f\n\r\t\"'\\/"[at])
			continue
		}
		if r, n := unicodeEscapes(v[i:]); n > 0 {
			b.WriteString(r)
			i += n - 1
			continue
		}
		b.WriteByte('\\')
		b.WriteByte(v[i])
	}
	return b.String()
}

// unicodeEscapes reads the run of \u escapes that v starts inside of (at its first u) and how many bytes it took: a run,
// because two escapes together can be one character.
func unicodeEscapes(v string) (string, int) {
	var units []uint16
	n := 0
	for strings.HasPrefix(v[n:], "u") && len(v) >= n+5 {
		unit, err := strconv.ParseUint(v[n+1:n+5], 16, 16)
		if err != nil {
			break
		}
		units = append(units, uint16(unit))
		if n += 5; !strings.HasPrefix(v[n:], `\u`) {
			return string(utf16.Decode(units)), n
		}
		n++
	}
	if len(units) == 0 {
		return "", 0
	}
	return string(utf16.Decode(units)), n - 1 // the last backslash belongs to what follows
}

// selectorToken reports whether one positional can be part of a selector: a term, or the || between alternatives.
func selectorToken(arg string) bool {
	arg = strings.TrimSpace(arg)
	if arg == "||" {
		return true
	}
	key, _, _ := strings.Cut(arg, "=")
	key = strings.ToLower(strings.TrimSpace(key))
	_, known := selectorKeys[key]
	_, unread := unreadKeys[key]
	return known || unread
}

// splitSelector reads the selector at the front of positionals. Clients send it as one positional or a word each; it takes
// as many as make one, and leaves the last keep positionals to the caller (fill's text). ok is false when there is none.
func splitSelector(args []string, keep int) (s selector, rest []string, ok bool, refused *rpcError) {
	words := 0
	for words < len(args)-keep && selectorToken(args[words]) {
		words++
	}
	for n := words; n > 0; n-- {
		parsed, bad := parseSelector(strings.Join(args[:n], " "))
		if bad == nil {
			return parsed, args[n:], true, nil
		}
		if refused == nil {
			refused = bad
		}
	}
	return selector{}, args, false, refused
}

// foldText is how two texts are compared: no outer space, one space between words, no case.
func foldText(s string) string { return strings.ToLower(strings.Join(strings.Fields(s), " ")) }

// ownText is the text a node is known by: its label, else its value, else its identifier.
func (n *node) ownText() string {
	for _, text := range []string{n.Label, n.Value, n.Identifier} {
		if strings.TrimSpace(text) != "" {
			return text
		}
	}
	return ""
}

// roleNamed reports whether a role a client writes names this node: its kind (text-field), its role (field) or its XCUI type
// (TextField), whatever the case and the dash.
func (n *node) roleNamed(role string) bool {
	plain := func(s string) string { return strings.ReplaceAll(foldText(s), "-", "") }
	want := plain(role)
	return want == plain(n.Kind) || want == plain(n.Role) || want == plain(n.Type)
}

func (t *term) holds(n *node) bool {
	same := func(have string) bool { return foldText(have) == foldText(t.text) }
	switch t.key {
	case "id":
		return same(n.Identifier)
	case "role":
		return n.roleNamed(t.text)
	case "label":
		return same(n.Label)
	case "value":
		return same(n.Value)
	case "text":
		return same(n.ownText())
	case "visible": // the rows are what a person sees
		return t.yes
	case "hittable":
		return n.Hittable == t.yes
	case "focused":
		return (n.Focused != nil) == t.yes
	case "hidden":
		return !t.yes
	case "editable":
		return (n.Editable != nil && n.Enabled) == t.yes
	case "selected":
		return (n.Selected != nil && *n.Selected) == t.yes
	case "checked": // only a control that has a state is checked or unchecked
		return n.Checked != nil && *n.Checked == t.yes
	case "enabled":
		return n.Enabled == t.yes
	}
	return false
}

// matches are the nodes the first alternative that names any node names.
func (s selector) matches(nodes []node) []*node {
	for _, terms := range s.alts {
		var found []*node
	each:
		for i := range nodes {
			for j := range terms {
				if !terms[j].holds(&nodes[i]) {
					continue each
				}
			}
			found = append(found, &nodes[i])
		}
		if len(found) > 0 {
			return found
		}
	}
	return nil
}

// oneControl picks the control out of matches that are one control to a person: exactly one is a control, and every other
// lies inside its frame (the text on a button). nil when they are more than one thing.
func oneControl(found []*node) *node {
	if len(found) == 1 {
		return found[0]
	}
	var control *node
	for _, n := range found {
		if interactiveKinds[n.Kind] {
			if control != nil {
				return nil
			}
			control = n
		}
	}
	if control == nil || control.Rect.Width <= 0 {
		return nil
	}
	for _, n := range found {
		r := control.Rect
		if n.center[0] < r.X || n.center[0] > r.X+r.Width || n.center[1] < r.Y || n.center[1] > r.Y+r.Height {
			return nil
		}
	}
	return control
}

const maxCandidates = 8

func notFound(what string) *rpcError {
	return &rpcError{Code: codeFailed, Reason: "selector_not_found", Message: "nothing on the screen matches " + clip(what, 200),
		Hint: "agent-device snapshot lists what is on the screen; scroll to reach what is not"}
}

// ambiguous refuses several matches and lists them, each with a ref pinned to the frame it was read in.
func ambiguous(what string, found []*node, gen uint64) *rpcError {
	lines := make([]string, 0, min(len(found), maxCandidates))
	for _, n := range found[:min(len(found), maxCandidates)] {
		line := *n
		line.Ref += "-s" + strconv.FormatUint(gen, 10)
		lines = append(lines, line.line(true))
	}
	return &rpcError{Code: codeAmbiguous, Reason: "selector_ambiguous",
		Message: strconv.Itoa(len(found)) + " elements match " + clip(what, 200),
		Hint:    "name one of them by its ref, or add a term:\n" + strings.Join(lines, "\n"),
		Details: map[string]any{"matches": len(found), "candidates": lines}}
}
