package serve

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/internal/strictjson"
	"frostline/schema"
)

// plainValue is what a remote client's environment value may look like: words, numbers, locale names and switches, never a
// path (no slash), a shell fragment or a control character. A launcher variable carrying a path is the client's own.
var plainValue = regexp.MustCompile(`^[A-Za-z0-9._:,@+%=#() -]{0,200}$`) //nolint:gochecknoglobals // a compiled constant

// childEnvPrefix names the caller variables the core hands to the app a call launches (FROSTLINE_CHILD_ENV_NAME=value sets
// NAME in the app). Only an admin token may send them.
const childEnvPrefix = "FROSTLINE_CHILD_ENV_"

// Policy is serve's decision on each call, after the transport has forced origin and device. It enforces, in order:
//
//  1. the verb is one serve carries, and the token holds a scope that names it (the verb's guard.serve_scope in the
//     catalog; an admin token holds every scope);
//  2. only an admin token may send launch secrets or flow environment (the typed forms of the flags the old HTTP table
//     left to admin: --secrets, --secret-env, which can set any variable of the app);
//  3. only an admin token may send FROSTLINE_CHILD_ENV_* (the launched app's own variables, the same power as --secret-env;
//     the other kept families, FROSTLINE_UITEST_* and FROSTLINE_UITARGET_*, only choose what a test runs);
//  4. the caller's environment is cut to the allowlist (verbs.json env_keep) and to plain values: a variable whose value
//     is a path (FROSTLINE_HOST_HOME, FROSTLINE_CTRL_SOCKET, FROSTLINE_DYLD_CACHE, ...) names a place on the client's
//     machine and means nothing, or something worse, on the box (REVIEW-1662 note 9).
//
// It never rewrites arguments: they are typed JSON and the core validates them. The scopes come from the generated
// catalog at construction, so no route can exist for a verb whose scope is not known.
type Policy struct {
	scopes map[string][]https.Scope
	pinned map[string]schema.PinnedRule
	keep   []string
}

// NewPolicy builds the policy from the catalog. A verb without a declared scope, or with a scope serve does not know, is a
// startup error, never a verb served by default.
func NewPolicy(cat *schema.Catalog) (*Policy, error) {
	declared, err := cat.ServeScopes()
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	pinned, err := cat.ServePinned()
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	p := &Policy{scopes: make(map[string][]https.Scope, len(declared)), pinned: pinned, keep: slices.Clone(cat.EnvKeep)}
	for verb, names := range declared {
		scopes := make([]https.Scope, 0, len(names))
		for _, n := range names {
			s := https.Scope(n)
			if !validScope(s) {
				return nil, fmt.Errorf("serve: verb %q names the unknown scope %q", verb, n)
			}
			scopes = append(scopes, s)
		}
		p.scopes[verb] = scopes
	}
	return p, nil
}

// Admit applies the policy to the call, with its own copy of the grant.
func (p *Policy) Admit(_ context.Context, grant https.Grant, call *wire.Call) error {
	verb := string(call.Verb)
	// Arguments are judged by their keys below, so a key given twice is refused here too, not only by the frame's decoder.
	if len(call.Args) > 0 && strictjson.Validate(call.Args) != nil {
		return fmt.Errorf("%w: %s: the arguments are not one strict JSON value (a key given twice?)", https.ErrScope, verb)
	}
	need, ok := p.scopes[verb]
	// An action that declares a scope of its own (net status: forward) replaces its verb's, only under a verb that is callable: the
	// word that introduces path verbs (`state`, `device`) has no scope, and an action in its arguments gives it none.
	if action := actionOf(call); action != "" && len(need) > 0 {
		if own, named := p.scopes[verb+" "+action]; named {
			need = own
		}
	}
	if verb == "_blob" {
		// The bundle verbs of _blob (need, assemble) are how an upload reaches the box; the catalog serves no verb to a scope
		// by name for it, so the scopes that carry a bundle are named here, and bundleGuard then allows only those two actions
		// on shas the caller's own manifest names (lab 5 replay: `up` was refused "_blob is not available through serve").
		need, ok = []https.Scope{ScopeDrive, ScopeInstall}, true
	}
	if !ok || len(need) == 0 {
		return fmt.Errorf("%w: %s is not available through serve", https.ErrScope, verb)
	}
	// A pinned grant is never an administrator, whatever its scopes: the admin-only verbs carry their own device and run
	// selectors (run - with d.on(...), autopsy --run) that the pin cannot narrow, so a pinned admin token (the store refuses to
	// mint one; an old file may hold one) is held to its non-admin scopes (REVIEW-1676-1678-1679, #1679 finding 2). The mcp verb
	// is for the drive scope, pinned or not: a session's tool calls hold the token's own scopes and device pin (MCPAuthority,
	// read by Code Mode's run policy), so a pinned token's `d.on(...)` reaches no other device.
	pinned := len(grant.Devices) > 0
	held := grant.Scopes
	if pinned {
		held = slices.DeleteFunc(slices.Clone(held), func(s https.Scope) bool { return s == ScopeAdmin })
	}
	admin := !pinned && slices.Contains(grant.Scopes, ScopeAdmin)
	if !admin && !slices.ContainsFunc(need, func(s https.Scope) bool { return slices.Contains(held, s) }) {
		return fmt.Errorf("%w: %s requires %s permission", https.ErrScope, verb, strings.Join(scopeNames(need), " or "))
	}
	// A launch that carries its app (a file slot on the call) installs it first, as `app add` does, so it needs the install
	// scope too; a launch by an installed app's name carries no slot and stays a drive verb.
	if (verb == "up" || verb == "relaunch") && len(call.FDs) > 0 && !admin && !slices.Contains(held, ScopeInstall) {
		return fmt.Errorf("%w: %s with an uploaded app requires install permission", https.ErrScope, verb)
	}
	if err := p.pinnedAdmit(verb, call, pinned, admin); err != nil {
		return err
	}
	if !admin && (len(call.LaunchSecrets) > 0 || len(call.FlowEnv) > 0) {
		return fmt.Errorf("%w: launch secrets and flow environment need admin permission", https.ErrScope)
	}
	kept := make(map[string]string, len(call.Env))
	for name, value := range maps.All(call.Env) {
		if !admin && strings.HasPrefix(name, childEnvPrefix) {
			continue // a launched app's own variables are the same power as --secret-env (REVIEW-1664 item 7)
		}
		if schema.EnvKept(p.keep, name, value) && plainValue.MatchString(value) {
			kept[name] = value
		}
	}
	call.Env = kept
	return nil
}

// actionOf is the action a call names ("status" of `net status`), or "" for a verb without one. It reads the exact key, as the
// core's decoder does: a struct would read `Action` as the action too, and admit on one the core never sees.
func actionOf(call *wire.Call) string {
	var args map[string]json.RawMessage
	var action string
	if json.Unmarshal(call.Args, &args) != nil || json.Unmarshal(args["action"], &action) != nil {
		return ""
	}
	return action
}

func scopeNames(scopes []https.Scope) []string {
	names := make([]string, len(scopes))
	for i, s := range scopes {
		names[i] = string(s)
	}
	return names
}

// pinnedAdmit refuses what a device-pinned token may not do whatever its scope: the transport already forced the call's own
// device, but a verb whose default is another device's run or that lists every device, a flag that names another device's run
// or state, or a value that names a run would reach past it. A rule's unprivileged values bind every non-admin token. The core
// is told only that the call is pinned (wire.Call.Pinned, for the snapshots it may name); the rest is decided here.
func (p *Policy) pinnedAdmit(verb string, call *wire.Call, pinned, admin bool) error {
	rule, ok := p.pinned[verb]
	if !ok || (!pinned && (admin || len(rule.Unprivileged) == 0)) {
		return nil
	}
	if pinned && rule.Refuse {
		return fmt.Errorf("%w: %s reaches other devices' runs; a token pinned to a device cannot use it (try status or logs)", https.ErrScope, verb)
	}
	var given map[string]json.RawMessage
	if err := json.Unmarshal(call.Args, &given); err != nil {
		return fmt.Errorf("%w: the arguments are not an object", https.ErrScope)
	}
	if pinned {
		for _, flag := range slices.Sorted(maps.Keys(rule.Args)) {
			if set(given[rule.Args[flag]]) {
				return fmt.Errorf("%w: %s %s reaches past the device this token is pinned to", https.ErrScope, verb, flag)
			}
		}
		if err := refusedWord(verb, given, rule.Values, "a token pinned to a device cannot name another device's run"); err != nil {
			return err
		}
	}
	if !admin {
		return refusedWord(verb, given, rule.Unprivileged, "it names a box path, which only an admin token may do")
	}
	return nil
}

// refusedWord refuses a call whose string argument starts with one of the refused words (the condition kind of wait --for).
func refusedWord(verb string, given map[string]json.RawMessage, refused map[string][]string, why string) error {
	for _, member := range slices.Sorted(maps.Keys(refused)) {
		var values []string // a repeatable flag arrives as a list, a single one as a string
		var one string
		if json.Unmarshal(given[member], &values) != nil {
			if json.Unmarshal(given[member], &one) != nil {
				continue
			}
			values = []string{one}
		}
		for _, value := range values {
			if fields := strings.Fields(value); len(fields) > 0 && slices.Contains(refused[member], fields[0]) {
				return fmt.Errorf("%w: %s %q: %s", https.ErrScope, verb, fields[0], why)
			}
		}
	}
	return nil
}

// set reports whether a typed argument was given: anything but absent, null, false, an empty string or an empty list.
func set(raw json.RawMessage) bool {
	switch string(bytes.TrimSpace(raw)) {
	case "", "null", "false", `""`, "[]":
		return false
	}
	return true
}
