package service

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"slices"
	"strings"

	"frostline/schema"
)

// Args is a call's decoded, validated arguments. The typed decode is the validation (design §3): unknown members, duplicate
// keys and out-of-range values are refused before anything runs.
type Args interface {
	// Argv is the canonical argument vector after the verb name, for the legacy adapter.
	Argv() []string
	// Force is the call's --force (an admin acting on another member's device).
	Force() bool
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
		if verb.Impl != string(ImplLegacy) || strings.HasPrefix(name, "_") || strings.Contains(name, " ") {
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
	case "forward", "run", "mcp", "setup", "exec", "serve": // forward only through forwardReadDecoder (SchemaDecoders)
		return true
	default:
		return false
	}
}

// SchemaDecoders registers the audited public legacy routes.
func SchemaDecoders(cat *schema.Catalog) map[string]ArgsDecoder {
	out := map[string]ArgsDecoder{}
	for name, route := range publicLegacyRoutes(cat) {
		if name == "forward" { // never audited as a legacy route; only its two reads are decoded, by forwardReadDecoder
			out[name] = forwardReadDecoder(cat.Parser(name), route.decoder)
			continue
		}
		if !route.audited {
			continue
		}
		decode := route.decoder
		switch name {
		case "test":
			decode = testBundleListDecoder(cat.Parser(name), decode)
		case "flow":
			decode = flowPlanDecoder(cat.Parser(name), decode)
		case "push-file":
			decode = pushFileDecoder(decode)
		case "record":
			decode = deferredRecordDecoder(cat.Parser(name), decode)
		}
		out[name] = decode
	}
	return out
}

// forwardReadDecoder lets only the two reads of `forward` through the core's decoders: ls and address. `agent` (the box end of
// a tunnel, which serve answers through the member's broker) and `ended` (it marks a live forward ended) never run as the
// service user from a call, whatever the origin. Without it the core answered "forward is not available through the Frostline
// service yet" and a token's forward scope could not even ask what its forwards were.
func forwardReadDecoder(grammar *schema.Grammar, decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		fields, ok := args.(schemaArgs)
		if !ok {
			return nil, fmt.Errorf("%w: forward arguments", ErrArgs)
		}
		var action string
		if json.Unmarshal(fields.raw["action"], &action) != nil || (action != "ls" && action != "address") {
			return nil, fmt.Errorf("%w: the service answers only forward ls and forward address", ErrArgs)
		}
		// Only what the read means: ls takes nothing, address takes the id. The agent-only fields (port, name, localhost, why)
		// and the deadline are refused rather than passed on to the CLI, which ignores them.
		for name, value := range fields.raw {
			if name == "action" || isNull(value) || (name == "id" && action == "address") {
				continue
			}
			if slices.ContainsFunc(grammar.Arguments, func(a *schema.Argument) bool { return a.Name == name && sameJSON(value, a.Default) }) {
				continue
			}
			return nil, fmt.Errorf("%w: forward %s takes no %s", ErrArgs, action, name)
		}
		return args, nil
	}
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
			out[name] = decode
		}
	}
	return out
}

// testBundleListDecoder keeps the private archive route read-only while the
// execution and result-output paths receive their own audit.
func testBundleListDecoder(grammar *schema.Grammar, decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		fields, ok := args.(schemaArgs)
		if !ok || string(bytes.TrimSpace(fields.raw["list"])) != "true" {
			return nil, fmt.Errorf("%w: the resident test route requires --list", ErrArgs)
		}
		for _, argument := range grammar.Arguments {
			raw := fields.raw[argument.Name]
			if len(raw) == 0 || isNull(raw) || sameJSON(raw, argument.Default) {
				continue
			}
			switch argument.Name {
			case "list", "target", "target_name", "hard_timeout":
			default:
				return nil, fmt.Errorf("%w: unsupported static test list argument %q", ErrArgs, argument.Name)
			}
		}
		path := FileArgument(args, "target")
		if !filepath.IsAbs(path) || filepath.Clean(path) != path || path == "/" || strings.ContainsRune(path, 0) {
			return nil, fmt.Errorf("%w: static test listing requires an absolute test products path", ErrArgs)
		}
		return args, nil
	}
}

func flowPlanDecoder(grammar *schema.Grammar, decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		decoded, ok := args.(schemaArgs)
		if !ok || string(bytes.TrimSpace(decoded.raw["dry_run"])) != "true" {
			return nil, fmt.Errorf("%w: the resident flow route requires --dry-run", ErrArgs)
		}
		for _, argument := range grammar.Arguments {
			value := decoded.raw[argument.Name]
			if len(value) == 0 || isNull(value) || sameJSON(value, argument.Default) {
				continue
			}
			switch argument.Name {
			case "file", "dry_run", "app_id", "hard_timeout":
			default:
				return nil, fmt.Errorf("%w: unsupported resident flow plan argument %q", ErrArgs, argument.Name)
			}
		}
		if timeout := decoded.raw["hard_timeout"]; len(timeout) != 0 && !isNull(timeout) {
			var seconds float64
			if json.Unmarshal(timeout, &seconds) != nil || seconds <= 0 || seconds > maxFlowPlanWallTime.Seconds() {
				return nil, fmt.Errorf("%w: resident flow planning deadline must be in (0, 30] seconds", ErrArgs)
			}
		}
		path := FileArgument(args, "file")
		ext := strings.ToLower(filepath.Ext(path))
		if !filepath.IsAbs(path) || filepath.Clean(path) != path || strings.ContainsRune(path, 0) || (ext != ".yaml" && ext != ".yml") {
			return nil, fmt.Errorf("%w: resident flow planning requires an absolute YAML file path", ErrArgs)
		}
		return args, nil
	}
}

// deferredRecordDecoder exposes only the bounded deferred recorder. Options
// that start secondary encoders or acquire external leases require their own audit.
func deferredRecordDecoder(grammar *schema.Grammar, decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		decoded, ok := args.(schemaArgs)
		if !ok {
			return nil, ErrArgs
		}
		record, ok := decoded.typed.(*schema.RecordArgs)
		if !ok {
			return nil, ErrArgs
		}
		actions := 0
		for _, flag := range []*bool{record.Background, record.Stop, record.Status} {
			if flag != nil && *flag {
				actions++
			}
		}
		if actions != 1 {
			return nil, fmt.Errorf("%w: choose exactly one of --background, --stop or --status", ErrArgs)
		}
		background := record.Background != nil && *record.Background
		if record.MaxMb != nil && (*record.MaxMb < 1 || *record.MaxMb > 3840) {
			return nil, fmt.Errorf("%w: --max-mb must be between 1 and 3840 for a deferred take", ErrArgs)
		}
		for _, argument := range grammar.Arguments {
			raw := decoded.raw[argument.Name]
			if len(raw) == 0 || isNull(raw) || sameJSON(raw, argument.Default) {
				continue
			}
			switch argument.Name {
			case "background", "stop", "status", "out", "hard_timeout":
				continue
			case "seconds", "fps", "every", "max_mb", "min_frames", "no_audio", "raw", "scale":
				if background {
					continue
				}
			}
			return nil, fmt.Errorf("%w: unsupported deferred recording argument %q", ErrArgs, argument.Name)
		}
		return args, nil
	}
}

func pushFileDecoder(decode ArgsDecoder) ArgsDecoder {
	return func(raw json.RawMessage) (Args, error) {
		args, err := decode(raw)
		if err != nil {
			return nil, err
		}
		source, app := FileArgument(args, "source"), FileArgument(args, "app")
		if source != "-" && (!filepath.IsAbs(source) || filepath.Clean(source) != source || source == "/" || strings.ContainsRune(source, 0)) {
			return nil, fmt.Errorf("%w: push-file requires an absolute file path", ErrArgs)
		}
		if !validPushApp(app) {
			return nil, fmt.Errorf("%w: push-file requires an installed app name or absolute .app path", ErrArgs)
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
				return nil, fmt.Errorf("%w: push-file destination must be a relative file path of at most 32 components", ErrArgs)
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
	case !ok || strings.Contains(verb, " "):
		return nil
	case v.Grammar == nil: // a verb without arguments (version, client): only {} decodes
		return decodeEmpty
	}
	return func(raw json.RawMessage) (Args, error) { return decodeSchema(cat, verb, raw) }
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
	path, err := schemaPath(cat, verb, fields)
	if err != nil {
		return nil, err
	}
	typed, err := schema.DecodeArgs(path, raw)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrArgs, err)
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

// RecordArguments returns generated arguments for the recording bridge.
func RecordArguments(args Args) *schema.RecordArgs {
	a, ok := args.(schemaArgs)
	if !ok {
		return nil
	}
	record, _ := a.typed.(*schema.RecordArgs)
	return record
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

// schemaPath selects the generated type for the chosen subcommand. Child
// types carry the parent fields as well as the child's arguments.
func schemaPath(cat *schema.Catalog, verb string, fields schema.RawArgs) (string, error) {
	path := verb
	for {
		g := cat.Parser(path)
		if g == nil {
			return "", fmt.Errorf("%w: unknown command %q", ErrArgs, path)
		}
		child, err := subcommand(g, fields)
		if err != nil {
			return "", err
		}
		if child == "" {
			return path, nil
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
func (a schemaArgs) Force() bool    { return string(bytes.TrimSpace(a.raw["force"])) == "true" }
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
