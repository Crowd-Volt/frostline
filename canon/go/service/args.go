package service

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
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

// legacyVerified limits dispatch to commands with legacy argv coverage.
func legacyVerified(name string) bool {
	switch name {
	case "back", "devices", "down", "key", "look", "multitouch", "screenshot",
		"swipe", "tap", "tap-label", "type", "up", "wait", "wait-for", "wait-stable":
		return true
	default:
		return false
	}
}

// SchemaDecoders builds the dispatch table from public legacy rows in the generated catalog.
// Require argv coverage before exposing a row to the socket.
func SchemaDecoders(cat *schema.Catalog) map[string]ArgsDecoder {
	out := map[string]ArgsDecoder{}
	for name, v := range cat.Verbs {
		if v.Impl != string(ImplLegacy) || strings.HasPrefix(name, "_") || !legacyVerified(name) {
			continue
		}
		if d := SchemaDecoder(cat, name); d != nil {
			out[name] = d
		}
	}
	return out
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
	raw  schema.RawArgs
	argv []string
}

func decodeSchema(cat *schema.Catalog, verb string, raw json.RawMessage) (Args, error) {
	if _, err := schema.DecodeArgs(verb, raw); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrArgs, err)
	}
	var fields schema.RawArgs
	if err := json.Unmarshal(raw, &fields); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrArgs, err)
	}
	argv, err := CanonicalArgv(cat, verb, fields)
	if err != nil {
		return nil, err
	}
	return schemaArgs{raw: fields, argv: argv}, nil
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
