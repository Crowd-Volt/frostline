package service

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"regexp"
	"strings"
	"unicode"

	"frostline/domain/lifecycle"
	"frostline/schema"
)

// ErrUnencodable is an argument set the canonical argv cannot carry unambiguously (a positional that starts with "-").
var ErrUnencodable = errors.New("arguments cannot be written as a command line")

// separatedPositionals says whether a verb's positionals may start with "-": an invite code is random base64url and
// older codes can lead with "-", the words after `device spawn PROGRAM` are the tool's own flags, and a place south of the
// equator has a latitude below 0. Such a command line
// carries "--" before the positionals, so the CLI reads every positional as a value however it starts. Every other verb
// still refuses such a value (plainTokens).
func separatedPositionals(verb string) bool {
	return verb == "_enroll" || verb == "device spawn" || verb == "device location"
}

// CanonicalArgv writes a verb's parsed arguments (keyed by argparse destination, as the generated parser produces them)
// back as one canonical command line for the legacy CLI: options first in grammar order, then positionals, then a
// sub-command and its own arguments. Values equal to their default are left out, so the CLI applies the same default.
// One argument set has exactly one canonical argv; parsing it gives the same arguments (the round-trip test).
func CanonicalArgv(cat *schema.Catalog, verb string, args schema.RawArgs) ([]string, error) {
	g := cat.Parser(verb)
	if g == nil {
		return nil, fmt.Errorf("%w: no grammar for %s", ErrArgs, verb)
	}
	return encode(cat, g, verb, args)
}

func encode(cat *schema.Catalog, g *schema.Grammar, path string, args schema.RawArgs) ([]string, error) {
	var options, positionals, tail []string
	separate := false            // a positional of this verb starts with "-": "--" goes before the positionals
	written := map[string]bool{} // destinations shared by several flags (orderedarg) are written once, in order
	for _, a := range g.Arguments {
		raw, ok := args[a.Name]
		if !ok || a.Action == "help" || isNull(raw) || written[a.Name] {
			continue
		}
		written[a.Name] = true
		if len(a.Flags) == 0 {
			if a.Action == "subparsers" {
				var child string
				if err := json.Unmarshal(raw, &child); err != nil {
					return nil, fmt.Errorf("%w: %s must be a sub-command", ErrArgs, a.Name)
				}
				sub := cat.Parser(strings.TrimSpace(path + " " + child))
				if sub == nil {
					return nil, fmt.Errorf("%w: no sub-command %s %s", ErrArgs, path, child)
				}
				rest, err := encode(cat, sub, path+" "+child, args)
				if err != nil {
					return nil, err
				}
				tail = append(append(tail, child), rest...)
				continue
			}
			if sameJSON(raw, a.Default) && a.Nargs.Pattern != "fixed" && !a.Required {
				continue // an optional positional at its default: absent
			}
			tokens, err := tokensOf(a, raw)
			if err != nil {
				return nil, err
			}
			if separatedPositionals(path) {
				for _, t := range tokens {
					separate = separate || strings.HasPrefix(t, "-")
				}
			} else if err := plainTokens(a, a.KindIn(args), tokens); err != nil {
				return nil, fmt.Errorf("%w%s", err, dashedLabel(path, a.Name, tokens[0]))
			}
			positionals = append(positionals, tokens...)
			continue
		}
		flag := longFlag(a.Flags)
		switch a.Action {
		case "storetrue":
			if string(bytes.TrimSpace(raw)) == "true" {
				options = append(options, flag)
			}
		case "storefalse":
			if string(bytes.TrimSpace(raw)) == "false" {
				options = append(options, flag)
			}
		case "append", "orderedarg":
			var items []json.RawMessage
			if err := json.Unmarshal(raw, &items); err != nil {
				return nil, fmt.Errorf("%w: %s must be a list", ErrArgs, a.Name)
			}
			if sameJSON(raw, a.Default) {
				continue
			}
			for _, item := range items {
				f, value := flag, item
				if a.Action == "orderedarg" {
					f = textFlag(g, a.Name)
					var secret struct {
						Secret *string `json:"secret"`
					}
					if bytes.HasPrefix(bytes.TrimSpace(item), []byte("{")) {
						if json.Unmarshal(item, &secret) != nil || secret.Secret == nil {
							return nil, fmt.Errorf("%w: %s item", ErrArgs, a.Name)
						}
						f, value = secretFlag(g, a.Name), mustQuote(*secret.Secret)
					}
				}
				tokens, err := tokensOf(a, value)
				if err != nil {
					return nil, err
				}
				more, err := flagged(a, f, tokens)
				if err != nil {
					return nil, err
				}
				options = append(options, more...)
			}
		default: // store, store_const, and the typed stores
			if sameJSON(raw, a.Default) {
				continue
			}
			tokens, err := tokensOf(a, raw)
			if err != nil {
				return nil, err
			}
			more, err := flagged(a, flag, tokens)
			if err != nil {
				return nil, err
			}
			options = append(options, more...)
		}
	}
	if separate {
		options = append(options, "--")
	}
	return append(append(options, positionals...), tail...), nil
}

// flagged attaches a single value with "=" (so a value that starts with "-" is never read as an option). A multi-value
// option is the flag and its tokens, which therefore must be plain: see plainTokens.
func flagged(a *schema.Argument, flag string, tokens []string) ([]string, error) {
	if len(tokens) == 1 {
		return []string{flag + "=" + tokens[0]}, nil
	}
	if err := plainTokens(a, a.IOKind, tokens); err != nil {
		return nil, err
	}
	return append([]string{flag}, tokens...), nil
}

// argparseNegative is argparse's own negative-number pattern (_negative_number_matcher): the only dash-led tokens the
// CLI's parser takes as values.
func argparseNegative(t string) bool {
	ok, err := regexp.MatchString(`^-\d+$|^-\d*\.\d+$`, t)
	return ok && err == nil
}

// plainTokens refuses a token that stands alone on the command line (a positional, or one value of a multi-value option)
// and that the CLI could read as something else: one led by "-" (an option to argparse, or to the CLI's global-option
// scan, which reads the flat argv before the verb's parser does) unless argparse itself takes it as a negative number,
// and the end-of-options marker. A lone hyphen is a positional in argparse and names stdin/stdout, for an argument that is a
// file for these arguments (kind, which io_when may give it).
func plainTokens(a *schema.Argument, kind schema.IOKind, tokens []string) error {
	for _, t := range tokens {
		if t == "-" && (kind == schema.InFile || kind == schema.OutFile) {
			continue
		}
		if strings.HasPrefix(t, "-") && !argparseNegative(t) {
			return fmt.Errorf("%w: %s value %q could be read as an option", ErrUnencodable, a.Name, t)
		}
	}
	return nil
}

// dashedLabel says how the label that plainTokens refused is found all the same: tap and wait are the verbs that take one alone on the line.
// What it names is meant to be pasted, so the label is written as one word of a shell. One with a control character is not repeated.
func dashedLabel(verb, argument, label string) string {
	rest := strings.TrimLeft(label, "- ")
	switch {
	case verb == "tap" && argument == "x" && strings.ContainsFunc(label, unicode.IsControl):
		return "; tap it by its place: frostline look --only buttons, then frostline tap X Y"
	case verb == "tap" && argument == "x":
		return "; give it as text: --text=" + lifecycle.ShellQuote(label)
	case verb == "wait" && argument == "label" && rest != "" && !strings.ContainsFunc(rest, unicode.IsControl):
		return "; leave the dash out and let it be part of a longer label: " + lifecycle.ShellQuote(rest) + " --contains"
	}
	return ""
}

func longFlag(flags []string) string {
	for _, f := range flags {
		if strings.HasPrefix(f, "--") {
			return f
		}
	}
	return flags[0]
}

// textFlag and secretFlag pick, among the arguments sharing an orderedarg destination, the one that carries text and the
// one that carries a named secret (up --app-arg / --secret-arg).
func textFlag(g *schema.Grammar, dest string) string   { return orderedFlag(g, dest, false) }
func secretFlag(g *schema.Grammar, dest string) string { return orderedFlag(g, dest, true) }

func orderedFlag(g *schema.Grammar, dest string, secret bool) string {
	for _, a := range g.Arguments {
		if a.Name == dest && a.Action == "orderedarg" && strings.Contains(longFlag(a.Flags), "secret") == secret {
			return longFlag(a.Flags)
		}
	}
	return ""
}

func mustQuote(s string) json.RawMessage {
	b, _ := json.Marshal(s) //nolint:errchkjson // a string always marshals
	return b
}

// tokensOf writes a value as command-line tokens: a list (nargs *, +, N, A...) element by element, a scalar as one.
func tokensOf(a *schema.Argument, raw json.RawMessage) ([]string, error) {
	raw = bytes.TrimSpace(raw)
	multi := a.Nargs.Pattern == "*" || a.Nargs.Pattern == "+" || a.Nargs.Pattern == "A..." || a.Nargs.Pattern == "..." ||
		(a.Nargs.Pattern == "fixed" && a.Nargs.Count != 1)
	if multi && len(raw) > 0 && raw[0] == '[' {
		var items []json.RawMessage
		if err := json.Unmarshal(raw, &items); err != nil {
			return nil, fmt.Errorf("%w: %s", ErrArgs, a.Name)
		}
		out := make([]string, 0, len(items))
		for _, item := range items {
			t, err := scalar(a, item)
			if err != nil {
				return nil, err
			}
			out = append(out, t)
		}
		return out, nil
	}
	t, err := scalar(a, raw)
	if err != nil {
		return nil, err
	}
	return []string{t}, nil
}

func scalar(a *schema.Argument, raw json.RawMessage) (string, error) {
	raw = bytes.TrimSpace(raw)
	switch {
	case a.Type == "_rect_arg" && len(raw) > 0 && raw[0] == '[':
		var rect []json.Number
		if err := json.Unmarshal(raw, &rect); err != nil || len(rect) != 4 {
			return "", fmt.Errorf("%w: %s must be X,Y,W,H", ErrArgs, a.Name)
		}
		parts := make([]string, 4)
		for i, n := range rect {
			parts[i] = n.String()
		}
		return strings.Join(parts, ","), nil
	case a.Type == "surprise_config" && len(raw) > 0 && raw[0] == '{':
		var b bytes.Buffer
		if err := json.Compact(&b, raw); err != nil {
			return "", fmt.Errorf("%w: %s", ErrArgs, a.Name)
		}
		return b.String(), nil
	case len(raw) == 0:
		return "", fmt.Errorf("%w: %s is empty", ErrArgs, a.Name)
	case raw[0] == '"':
		var s string
		if err := json.Unmarshal(raw, &s); err != nil {
			return "", fmt.Errorf("%w: %s", ErrArgs, a.Name)
		}
		return s, nil
	case raw[0] == '-' || (raw[0] >= '0' && raw[0] <= '9'):
		return string(raw), nil // the JSON number as written
	case string(raw) == "true" || string(raw) == "false":
		return strings.ToUpper(string(raw[:1])) + string(raw[1:]), nil // Python's bool spelling
	}
	return "", fmt.Errorf("%w: %s has a value no command line can carry", ErrArgs, a.Name)
}

func isNull(raw json.RawMessage) bool { return string(bytes.TrimSpace(raw)) == "null" }

// sameJSON compares two JSON values by meaning (numbers by their decimal value).
func sameJSON(a, b json.RawMessage) bool {
	if len(bytes.TrimSpace(b)) == 0 {
		return isNull(a)
	}
	var x, y any
	da, db := json.NewDecoder(bytes.NewReader(a)), json.NewDecoder(bytes.NewReader(b))
	da.UseNumber()
	db.UseNumber()
	if da.Decode(&x) != nil || db.Decode(&y) != nil {
		return false
	}
	return reflect.DeepEqual(normalizeNumbers(x), normalizeNumbers(y))
}

func normalizeNumbers(v any) any {
	switch t := v.(type) {
	case json.Number:
		if f, err := t.Float64(); err == nil {
			return f
		}
		return string(t)
	case []any:
		for i := range t {
			t[i] = normalizeNumbers(t[i])
		}
		return t
	case map[string]any:
		for k := range t {
			t[k] = normalizeNumbers(t[k])
		}
		return t
	default:
		return v
	}
}
