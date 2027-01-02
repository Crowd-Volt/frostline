package service

import (
	"maps"
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

func TestManifestAndAllowlistFromTheCompiledSchema(t *testing.T) {
	cat := catalog(t)
	m, err := ManifestFromSchema(cat)
	if err != nil {
		t.Fatal(err)
	}
	if m.Len() < 71 { // 71 top-level verbs; their sub-forms ("data list") are rows of them
		t.Fatalf("%d verbs", m.Len())
	}
	tap, ok := m.Lookup("tap")
	if !ok || tap.Impl != ImplGo || tap.Guard.DeviceGate != "owner" {
		t.Fatalf("%+v", tap)
	}
	if _, ok := m.Lookup("stop"); ok {
		t.Fatal("stop is an alias of down: there are no aliases")
	}
	for _, path := range []string{"state clear", "device rotate", "app add"} {
		if v, ok := m.Lookup(path); !ok || v.Name != path {
			t.Fatalf("%s is a verb of its own: %+v", path, v)
		}
	}
	for _, word := range []string{"state", "device", "app"} {
		if _, ok := m.Lookup(word); ok {
			t.Fatalf("%s only introduces path verbs, and is no verb", word)
		}
	}
	keep, err := EnvKeepFromSchema(cat.EnvKeep)
	if err != nil || !keep.Allowed("FROSTLINE_OUTPUT") || keep.Allowed("PATH") {
		t.Fatal(err)
	}
	dec := SchemaDecoders(cat)
	for _, never := range []string{"run", "mcp", "setup", "exec", "_supervise", "_evidence", "_scrub", "_read-run", "_shot"} {
		if dec[never] != nil {
			t.Errorf("%s is reachable through the legacy route", never)
		}
	}
}

// An argument that reaches a device, session, run or snapshot carries one name: the manifest refuses one that takes a list, which
// the custody check would not read (REVIEW-2006b H3).
func TestTheManifestRefusesAListValuedReachingArgument(t *testing.T) {
	for _, list := range []func(a *schema.Argument){
		func(a *schema.Argument) { a.Action = "append" },
		func(a *schema.Argument) { a.Nargs = schema.Arity{Pattern: "+"} },
		func(a *schema.Argument) { a.Nargs = schema.Arity{Count: 2} },
	} {
		cat := catalog(t)
		up := cat.Verbs["up"]
		parser := up.Grammar()
		if parser == nil {
			t.Fatal("up has no grammar")
		}
		grammar := *parser
		grammar.Arguments = slices.Clone(grammar.Arguments)
		found := false
		for i, a := range grammar.Arguments {
			if a.Name == "from_device" {
				changed := *a
				list(&changed)
				grammar.Arguments[i] = &changed
				found = true
			}
		}
		cat.Verbs = maps.Clone(cat.Verbs)
		cat.Verbs["up"] = up.WithGrammar(&grammar)
		if _, err := ManifestFromSchema(cat); !found || err == nil || !strings.Contains(err.Error(), "list of values") {
			t.Errorf("a list-valued up --from was accepted: found %v, %v", found, err)
		}
	}
}
