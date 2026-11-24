package service

import (
	"strings"

	"bytes"
	"encoding/json"
	"errors"
	"fmt"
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

// LegacyVerbs are the verbs the service runs through the legacy CLI: the ones with recorded end-to-end parity cases
// (canon/go/parity/corpus). Every other verb is refused until its cases exist. `forward` is never one of them: a forward
// keeps its own route (the member's direct sudo rule to the privileged supervisor, root's ruling 4).
func LegacyVerbs() []string {
	return []string{"back", "down", "key", "look", "screenshot", "swipe", "tap", "tap-label", "type", "up", "wait",
		"wait-for", "wait-stable"}
}

// SchemaDecoders decodes the legacy verbs through the generated schema: the generated decoder validates the arguments
// (types, unknown members), and CanonicalArgv writes them for the legacy CLI.
func SchemaDecoders(cat *schema.Catalog) map[string]ArgsDecoder {
	out := map[string]ArgsDecoder{}
	for _, name := range LegacyVerbs() {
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
