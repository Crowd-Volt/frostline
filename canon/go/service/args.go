package service

import (
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"slices"
	"strings"

	"frostline/domain/nextstep"
	"frostline/schema"
)

// Args is a call's decoded, validated arguments. The typed decode is the validation (design §3): unknown members, duplicate
// keys and out-of-range values are refused before anything runs.
type Args interface {
	// Argv is the canonical argument vector after the verb name, for the legacy adapter.
	Argv() []string
	// Sub is the verb's action ("data list" → "list"), when it has one.
	Sub() string
	// Flags are the raw flags the setup/update look-only rule reads.
	Flags() []string
}

// ArgsDecoder decodes one verb's args object.
type ArgsDecoder func(raw json.RawMessage) (Args, error)

// ErrArgs is the class of argument refusals.
var ErrArgs = errors.New("invalid arguments")

// legacyRoute records whether a public legacy command has passed dispatch review.
type legacyRoute struct {
	decoder ArgsDecoder
	audited bool
}

// publicLegacyRoutes derives candidates from the catalog. An unaudited candidate
// has an encoder for parity checks, but cannot be registered with the server.
func publicLegacyRoutes(cat *schema.Catalog) map[string]legacyRoute {
	routes := make(map[string]legacyRoute)
	for name, verb := range cat.Verbs {
		if verb.Impl != string(ImplLegacy) || strings.HasPrefix(name, "_") || !cat.Callable(name) {
			continue
		}
		var manifest struct {
			Guard Guard `json:"guard"`
		}
		if err := json.Unmarshal(verb.Manifest, &manifest); err != nil {
			continue
		}
		if manifest.Guard.SharedBox != "member" && manifest.Guard.SharedBox != "member inspection only" {
			continue
		}
		decode := SchemaDecoder(cat, name)
		if decode != nil {
			status, _ := schema.CoreRoute(name)
			routes[name] = legacyRoute{decoder: decode, audited: (status == schema.RouteCore || status == schema.RoutePublic) && !legacyNever(name)}
		}
	}
	return routes
}

func legacyNever(name string) bool {
	switch name {
	case "run", "mcp", "setup", "exec", "serve":
		return true
	default:
		return false
	}
}

// SchemaDecoders registers the audited public legacy routes.
func SchemaDecoders(cat *schema.Catalog) map[string]ArgsDecoder {
	out := map[string]ArgsDecoder{}
	for name, route := range publicLegacyRoutes(cat) {
		if !route.audited {
			continue
		}
		out[name] = route.decoder
	}
	return out
}

// NativeDecoders decodes the verbs the core serves with its own Go handler (impl go), through the same generated
// grammar. They are not legacy routes: the Python argv oracle and the audited legacy set do not apply to them.
func NativeDecoders(cat *schema.Catalog) map[string]ArgsDecoder {
	out := map[string]ArgsDecoder{}
	for name, verb := range cat.Verbs {
		if verb.Impl != string(ImplGo) {
			continue
		}
		if decode := SchemaDecoder(cat, name); decode != nil {
			if name == "state push" {
				decode = pushFileDecoder(decode)
			}
			out[name] = decode
		}
	}
	return out
}

func pushFileDecoder(decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		source, app := FileArgument(args, "source"), FileArgument(args, "app")
		if source != "-" && (!filepath.IsAbs(source) || filepath.Clean(source) != source || source == "/" || strings.ContainsRune(source, 0)) {
			return nil, fmt.Errorf("%w: state push requires an absolute file path", ErrArgs)
		}
		if !validPushApp(app) {
			return nil, fmt.Errorf("%w: state push requires an installed app name or absolute .app path", ErrArgs)
		}
		dest, place := FileArgument(args, "dest"), FileArgument(args, "to")
		if dest == "" {
			if place == "home" {
				return nil, fmt.Errorf("%w: --to home requires a destination", ErrArgs)
			}
		} else {
			parts := strings.FieldsFunc(dest, func(r rune) bool { return r == '/' })
			if filepath.IsAbs(dest) || strings.ContainsRune(dest, 0) || len(parts) == 0 || len(parts) > 32 ||
				strings.HasPrefix(parts[0], ".frostline") || slices.Contains(parts, ".") || slices.Contains(parts, "..") {
				return nil, fmt.Errorf("%w: state push destination must be a relative file path of at most 32 components", ErrArgs)
			}
		}
		return args, nil
	}
}

func validPushApp(app string) bool {
	if strings.ContainsAny(app, "\\\x00") {
		return false
	}
	if filepath.IsAbs(app) {
		return filepath.Clean(app) == app && filepath.Ext(app) == ".app" && filepath.Base(app) != ".app"
	}
	parts := strings.Split(app, "/")
	if len(parts) > 2 {
		return false
	}
	for _, part := range parts {
		if part == "" || strings.HasPrefix(part, ".") || strings.HasPrefix(part, "~") {
			return false
		}
	}
	return true
}

// SchemaDecoder is one verb's decoder through the generated schema (nil for a verb the schema does not know): a ported
// Go verb registers its own with it.
func SchemaDecoder(cat *schema.Catalog, verb string) ArgsDecoder {
	v, ok := cat.Verbs[verb]
	switch {
	case !ok || !cat.Callable(verb):
		return nil
	case v.Grammar() == nil: // a verb without arguments (version, client): only {} decodes
		return decodeEmpty
	}
	return func(raw json.RawMessage) (Args, error) {
		if verb == "test" && headlessCall(raw) { // `test xctest --headless` has a grammar of its own
			return decodeSchema(cat, "test xctest --headless", raw)
		}
		return decodeSchema(cat, verb, raw)
	}
}

// headlessCall is a test call that names --headless.
func headlessCall(raw json.RawMessage) bool {
	var call struct {
		Headless bool `json:"headless"`
	}
	return json.Unmarshal(raw, &call) == nil && call.Headless
}

type schemaArgs struct {
	typed schema.Arguments
	raw   schema.RawArgs
	argv  []string
}

func decodeSchema(cat *schema.Catalog, verb string, raw json.RawMessage) (Args, error) {
	var fields schema.RawArgs
	if err := json.Unmarshal(raw, &fields); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrArgs, err)
	}
	path, front, err := schemaPath(cat, verb, fields)
	if err != nil {
		return nil, err
	}
	typed, err := schema.DecodeArgs(path, raw)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrArgs, err)
	}
	if len(front) > 0 {
		return nil, frontRefusal(path, front)
	}
	argv, err := CanonicalArgv(cat, verb, fields)
	if err != nil {
		return nil, err
	}
	return schemaArgs{typed: typed, raw: fields, argv: argv}, nil
}

// TypedArguments returns the generated arguments validated by SchemaDecoder.
func TypedArguments(args Args) schema.Arguments {
	a, ok := args.(schemaArgs)
	if !ok {
		return nil
	}
	return a.typed
}

// RecordArguments returns generated arguments for the recording bridge (empty ones for a call that carries none of the kind).
func RecordArguments(args Args) *schema.RecordArgs {
	if a, ok := args.(schemaArgs); ok {
		if record, isRecord := a.typed.(*schema.RecordArgs); isRecord && record != nil {
			return record
		}
	}
	return &schema.RecordArgs{}
}

// FileArgument returns a typed path value from decoded schema arguments.
func FileArgument(args Args, field string) string {
	a, ok := args.(schemaArgs)
	if !ok {
		return ""
	}
	var value string
	if json.Unmarshal(a.raw[field], &value) != nil {
		return ""
	}
	return value
}

// frontRefusal refuses a call that names arguments the catalog marks front (verbs.json `front`). The frostline command acts on
// them; the service never does, and a call it ran without them would answer as if they had been done.
func frontRefusal(path string, named []*schema.Argument) *Failure {
	names := make([]string, len(named))
	for i, a := range named {
		names[i] = a.DisplayName()
	}
	flags := strings.Join(names, " ")
	f := Fail(ClassUsage, path+" "+flags+" does not run in the Frostline service, so nothing ran")
	f.Why = "Only the frostline command acts on " + flags + ", on the caller's side."
	f.SetText("why", f.Why)
	// a current frostline command never sends these here (its own code runs them); MCP, Code Mode, a raw call or an older one does
	f.Step = nextstep.Help(path).Hint("call " + path + " without " + flags + ", or run it with " + flags +
		" in a shell; if you just did, update this machine's Frostline: an older one sends it to the service")
	return f
}

// schemaPath selects the generated type for the chosen subcommand, and lists the front arguments the call names on the way
// there. Child types carry the parent fields as well as the child's arguments.
func schemaPath(cat *schema.Catalog, verb string, fields schema.RawArgs) (path string, front []*schema.Argument, _ error) {
	path = verb
	for {
		g := cat.Parser(path)
		if g == nil {
			return "", nil, fmt.Errorf("%w: unknown command %q", ErrArgs, path)
		}
		front = append(front, g.FrontGiven(fields)...)
		child, err := subcommand(g, fields)
		if err != nil {
			return "", nil, err
		}
		if child == "" {
			return path, front, nil
		}
		path += " " + child
	}
}

func subcommand(g *schema.Grammar, fields schema.RawArgs) (string, error) {
	for _, argument := range g.Arguments {
		value := fields[argument.Name]
		if argument.Action != "subparsers" || len(value) == 0 || isNull(value) {
			continue
		}
		for _, choice := range argument.Choices {
			if sameJSON(choice, value) {
				var child string
				if err := json.Unmarshal(choice, &child); err != nil {
					return "", fmt.Errorf("%w: %w", ErrArgs, err)
				}
				return child, nil
			}
		}
		return "", fmt.Errorf("%w: invalid subcommand for %s", ErrArgs, argument.Name)
	}
	return "", nil
}

func (a schemaArgs) Argv() []string { return a.argv }
func (a schemaArgs) Sub() string {
	var s string
	if json.Unmarshal(a.raw["action"], &s) != nil {
		return ""
	}
	return s
}

// Flags are the canonical argv's option tokens, without values (the setup/update look-only rule reads them).
func (a schemaArgs) Flags() []string {
	var out []string
	for _, t := range a.argv {
		if strings.HasPrefix(t, "-") {
			flag, _, _ := strings.Cut(t, "=")
			out = append(out, flag)
		}
	}
	return out
}

func decodeEmpty(raw json.RawMessage) (Args, error) {
	var fields schema.RawArgs
	if err := json.Unmarshal(raw, &fields); err != nil || len(fields) != 0 {
		return nil, fmt.Errorf("%w: this command takes no arguments", ErrArgs)
	}
	return schemaArgs{raw: fields, argv: []string{}}, nil
}

// callAction is the action a call's arguments name (`flow` of `test flow`), or "" when they name none.
func callAction(raw json.RawMessage) string {
	var fields map[string]json.RawMessage // the exact key: a struct would read `Action` as the action too
	var action string
	if json.Unmarshal(raw, &fields) != nil || json.Unmarshal(fields["action"], &action) != nil {
		return ""
	}
	return action
}
