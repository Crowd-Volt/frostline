package serve

import (
	"context"
	"errors"
	"maps"
	"slices"
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/schema"
)

func testPolicy(t *testing.T) *Policy {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	p, err := NewPolicy(&cat)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func policyCall(verb wire.VerbName) *wire.Call {
	return &wire.Call{Verb: verb, Env: map[string]string{}, Args: []byte(`{}`), Origin: wire.OriginServe}
}

func TestPolicyScopePerVerb(t *testing.T) {
	p := testPolicy(t)
	grant := func(scopes ...https.Scope) https.Grant { return https.Grant{Name: "t", Scopes: scopes} }
	for _, c := range []struct {
		verb  wire.VerbName
		scope https.Scope
		want  bool
	}{
		{"tap", ScopeDrive, true}, {"tap", ScopeInstall, false}, {"tap", ScopeForward, false}, {"tap", ScopeAdmin, true},
		{"add", ScopeDrive, false}, {"add", ScopeInstall, true}, {"apps", ScopeDrive, true}, {"apps", ScopeInstall, true},
		{"apps", ScopeForward, false}, {"forward", ScopeForward, true}, {"forward", ScopeDrive, false}, {"forward", ScopeAdmin, true},
		{"flow", ScopeDrive, false}, {"flow", ScopeInstall, false}, {"flow", ScopeAdmin, true},
		{"_blob", ScopeAdmin, false}, {"_blob", ScopeDrive, false}, {"_supervise", ScopeAdmin, false},
		{"no-such-verb", ScopeAdmin, false}, {"", ScopeAdmin, false},
	} {
		err := p.Admit(context.Background(), grant(c.scope), policyCall(c.verb))
		if (err == nil) != c.want {
			t.Errorf("%s with %s: %v, want allowed=%v", c.verb, c.scope, err, c.want)
		}
		if err != nil && !errors.Is(err, https.ErrScope) {
			t.Errorf("%s with %s: %v is not a scope refusal", c.verb, c.scope, err)
		}
	}
	if err := p.Admit(context.Background(), grant(), policyCall("tap")); err == nil {
		t.Fatal("a token with no scope may call tap")
	}
	if err := p.Admit(context.Background(), grant(ScopeInstall, ScopeDrive), policyCall("tap")); err != nil {
		t.Fatalf("any one scope is enough: %v", err)
	}
}

// Code Mode's inner calls are not narrowed by the token, so `run` (and its sub-forms) is admin only until they are.
func TestPolicyRunIsAdminOnly(t *testing.T) {
	p := testPolicy(t)
	for _, scope := range []https.Scope{ScopeDrive, ScopeInstall, ScopeForward} {
		if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{scope}}, policyCall("run")); !errors.Is(err, https.ErrScope) {
			t.Errorf("a %s token may call run: %v", scope, err)
		}
	}
	if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{ScopeAdmin}}, policyCall("run")); err != nil {
		t.Errorf("an admin token may not call run: %v", err)
	}
}

func TestPolicyKeepsOnlyAllowedEnvironment(t *testing.T) {
	p := testPolicy(t)
	call := policyCall("tap")
	call.Env = map[string]string{"NO_COLOR": "1", "PATH": "/evil", "LD_PRELOAD": "/x.so", "FROSTLINE_STATE": "/x", "LANG": "/tmp/evil",
		"FROSTLINE_UITEST_FOO": "1", "SUDO_USER": "root", "FROSTLINE_GATED": "1"}
	if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{ScopeDrive}}, call); err != nil {
		t.Fatal(err)
	}
	var got []string
	for name := range call.Env {
		got = append(got, name)
	}
	slices.Sort(got)
	if want := []string{"FROSTLINE_UITEST_FOO", "NO_COLOR"}; !slices.Equal(got, want) {
		t.Fatalf("kept %v, want %v", got, want)
	}
	// A kept variable whose value is a path, a shell fragment or a long string is the client's own, not the box's.
	call = policyCall("tap")
	call.Env = map[string]string{"FROSTLINE_HOST_HOME": "/Users/me", "FROSTLINE_CTRL_SOCKET": "/tmp/x.sock", "FROSTLINE_DYLD_CACHE": "/Users/me/c",
		"FROSTLINE_XCT_DERIVED": "../d", "FROSTLINE_UITEST_A": "1;rm -rf", "FROSTLINE_UITEST_B": strings.Repeat("a", 201), "FROSTLINE_UITEST_C": "a\nb",
		"COLUMNS": "120", "NO_COLOR": "1"}
	if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{ScopeDrive}}, call); err != nil {
		t.Fatal(err)
	}
	if len(call.Env) != 2 || call.Env["COLUMNS"] != "120" || call.Env["NO_COLOR"] != "1" {
		t.Fatalf("kept %v, want COLUMNS and NO_COLOR only", call.Env)
	}
	// An admin token's environment is cut the same way: the allowlist is not a scope.
	call = policyCall("tap")
	call.Env = map[string]string{"PATH": "/evil", "NO_COLOR": "1"}
	if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{ScopeAdmin}}, call); err != nil || len(call.Env) != 1 {
		t.Fatalf("admin env %v %v", call.Env, err)
	}
	// A nil environment still comes out as an object, which the core's decoder requires.
	call = policyCall("tap")
	call.Env = nil
	if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{ScopeDrive}}, call); err != nil || call.Env == nil {
		t.Fatalf("nil env: %v %v", call.Env, err)
	}
}

// FROSTLINE_CHILD_ENV_* sets variables in the launched app, the same power as --secret-env, so only an admin token keeps them
// (REVIEW-1664 item 7). The test-selection families stay for a drive token.
func TestPolicyChildEnvIsAdminOnly(t *testing.T) {
	p := testPolicy(t)
	for _, c := range []struct {
		scope https.Scope
		want  []string
	}{
		{ScopeDrive, []string{"FROSTLINE_UITARGET_X", "FROSTLINE_UITEST_Y"}},
		{ScopeAdmin, []string{"FROSTLINE_CHILD_ENV_Z", "FROSTLINE_UITARGET_X", "FROSTLINE_UITEST_Y"}},
	} {
		call := policyCall("up")
		call.Env = map[string]string{"FROSTLINE_CHILD_ENV_Z": "1", "FROSTLINE_UITARGET_X": "1", "FROSTLINE_UITEST_Y": "1"}
		if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{c.scope}}, call); err != nil {
			t.Fatal(err)
		}
		got := slices.Sorted(maps.Keys(call.Env))
		if !slices.Equal(got, c.want) {
			t.Errorf("%s kept %v, want %v", c.scope, got, c.want)
		}
	}
}

func TestPolicyLaunchSecretsAndFlowEnvNeedAdmin(t *testing.T) {
	p := testPolicy(t)
	for _, c := range []struct {
		name  string
		set   func(*wire.Call)
		scope https.Scope
		want  bool
	}{
		{"secrets drive", func(c *wire.Call) { c.LaunchSecrets = map[string]string{"K": "v"} }, ScopeDrive, false},
		{"flow env drive", func(c *wire.Call) { c.FlowEnv = map[string]string{"K": "v"} }, ScopeDrive, false},
		{"secrets admin", func(c *wire.Call) { c.LaunchSecrets = map[string]string{"K": "v"} }, ScopeAdmin, true},
		{"flow env admin", func(c *wire.Call) { c.FlowEnv = map[string]string{"K": "v"} }, ScopeAdmin, true},
		{"none drive", func(*wire.Call) {}, ScopeDrive, true},
	} {
		call := policyCall("up")
		c.set(call)
		err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{c.scope}}, call)
		if (err == nil) != c.want || (err != nil && !errors.Is(err, https.ErrScope)) {
			t.Errorf("%s: %v, want allowed=%v", c.name, err, c.want)
		}
	}
}

func TestNewPolicyRefusesAVerbWithoutAScope(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	bare := schema.Catalog{Verbs: map[string]schema.Verb{"tap": {Name: "tap", Manifest: []byte(`{"guard":{}}`)}}, EnvKeep: cat.EnvKeep}
	if _, err = NewPolicy(&bare); err == nil {
		t.Fatal("a verb with no serve_scope is served by default")
	}
	odd := schema.Catalog{Verbs: map[string]schema.Verb{"tap": {Name: "tap", Manifest: []byte(`{"guard":{"serve_scope":["root"]}}`)}}}
	if _, err = NewPolicy(&odd); err == nil {
		t.Fatal("an unknown scope is accepted")
	}
}

// Every scope a verb names is one a token can hold, and every scope a token can hold names at least one verb.
func TestCatalogScopesAndTokenScopesAgree(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	scopes, err := cat.ServeScopes()
	if err != nil {
		t.Fatal(err)
	}
	used := map[https.Scope]bool{}
	for verb, names := range scopes {
		for _, n := range names {
			if !validScope(https.Scope(n)) {
				t.Errorf("verb %s names %q, which no token can hold", verb, n)
			}
			used[https.Scope(n)] = true
		}
	}
	for _, s := range []https.Scope{ScopeDrive, ScopeInstall, ScopeForward, ScopeAdmin} {
		if !used[s] {
			t.Errorf("no verb is served under the %s scope", s)
		}
	}
}
