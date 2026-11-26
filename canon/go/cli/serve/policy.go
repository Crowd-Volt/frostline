package serve

import (
	"context"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"

	"frostline/api/https"
	"frostline/api/wire"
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
//  4. the caller's environment is cut to the allowlist (verbs/env_keep.json) and to plain values: a variable whose value
//     is a path (FROSTLINE_HOST_HOME, FROSTLINE_CTRL_SOCKET, FROSTLINE_DYLD_CACHE, ...) names a place on the client's
//     machine and means nothing, or something worse, on the box (REVIEW-1662 note 9).
//
// It never rewrites arguments: they are typed JSON and the core validates them. The scopes come from the generated
// catalog at construction, so no route can exist for a verb whose scope is not known.
type Policy struct {
	scopes map[string][]https.Scope
	keep   []string
}

// NewPolicy builds the policy from the catalog. A verb without a declared scope, or with a scope serve does not know, is a
// startup error, never a verb served by default.
func NewPolicy(cat *schema.Catalog) (*Policy, error) {
	declared, err := cat.ServeScopes()
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	p := &Policy{scopes: make(map[string][]https.Scope, len(declared)), keep: slices.Clone(cat.EnvKeep)}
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
	need, ok := p.scopes[verb]
	if !ok || len(need) == 0 {
		return fmt.Errorf("%w: %s is not available through serve", https.ErrScope, verb)
	}
	admin := slices.Contains(grant.Scopes, ScopeAdmin)
	if !admin && !slices.ContainsFunc(need, func(s https.Scope) bool { return slices.Contains(grant.Scopes, s) }) {
		return fmt.Errorf("%w: %s requires %s permission", https.ErrScope, verb, strings.Join(scopeNames(need), " or "))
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

func scopeNames(scopes []https.Scope) []string {
	names := make([]string, len(scopes))
	for i, s := range scopes {
		names[i] = string(s)
	}
	return names
}
