package schema

import (
	"encoding/json"
	"slices"
	"testing"
)

func TestEveryVerbDeclaresAServeScope(t *testing.T) {
	cat, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	scopes, err := cat.ServeScopes()
	if err != nil {
		t.Fatal(err)
	}
	known := []string{"drive", "install", "forward", "admin"}
	top := 0
	for name, v := range cat.Verbs {
		if len(name) == 0 || slices.Contains([]rune(name), ' ') {
			continue
		}
		top++
		got, ok := scopes[name]
		if !ok {
			t.Errorf("verb %q has no entry", name)
		}
		for _, s := range got {
			if !slices.Contains(known, s) {
				t.Errorf("verb %q names the unknown scope %q", name, s)
			}
		}
		if name[0] == '_' && len(got) != 0 {
			t.Errorf("internal verb %q is served: %v", name, got)
		}
		for _, alias := range v.Aliases {
			if !slices.Equal(scopes[alias], got) {
				t.Errorf("alias %q of %q has scopes %v, want %v", alias, name, scopes[alias], got)
			}
		}
	}
	if top < 50 {
		t.Fatalf("only %d verbs in the catalog", top)
	}
	want := map[string][]string{
		"tap": {"drive"}, "look": {"drive"}, "up": {"drive"}, "add": {"install"}, "push-file": {"install"},
		"apps": {"drive", "install"}, "forward": {"forward"}, "flow": {"drive"}, "autopsy": {"drive"}, "net": {"drive"}, "run": {"admin"}, "_blob": {}, "gc": {"admin"},
	}
	for verb, w := range want {
		if got := scopes[verb]; !slices.Equal(got, w) {
			t.Errorf("%s: scopes %v, want %v", verb, got, w)
		}
	}
}

func TestServeScopesRefuseAVerbWithoutOne(t *testing.T) {
	for _, manifest := range []string{`{}`, `{"guard":{}}`, `{"guard":{"serve_scope":null}}`, `not json`} {
		cat := &Catalog{Verbs: map[string]Verb{"tap": {Name: "tap", Manifest: json.RawMessage(manifest)}}}
		if _, err := cat.ServeScopes(); err == nil {
			t.Errorf("manifest %s: no error", manifest)
		}
	}
	cat := &Catalog{Verbs: map[string]Verb{"tap": {Name: "tap", Manifest: json.RawMessage(`{"guard":{"serve_scope":[]}}`)}}}
	if got, err := cat.ServeScopes(); err != nil || len(got["tap"]) != 0 {
		t.Fatalf("an empty list is a verb serve never carries: %v %v", got, err)
	}
}

// A sub-form's scope list is its verb's: serve applies the verb's, so a differing one must fail at startup, not be ignored.
func TestServeScopesRefuseASubFormThatDiffersFromItsVerb(t *testing.T) {
	row := func(scope string) Verb {
		return Verb{Manifest: json.RawMessage(`{"guard":{"serve_scope":` + scope + `}}`)}
	}
	cat := &Catalog{Verbs: map[string]Verb{"trust": row(`["admin"]`), "trust add-root": row(`["admin"]`)}}
	if _, err := cat.ServeScopes(); err != nil {
		t.Fatalf("an equal sub-form: %v", err)
	}
	cat.Verbs["trust add-root"] = row(`["drive"]`)
	if _, err := cat.ServeScopes(); err == nil {
		t.Fatal("a sub-form with another scope than its verb was accepted")
	}
	cat.Verbs["trust add-root"] = Verb{Manifest: json.RawMessage(`{}`)}
	if _, err := cat.ServeScopes(); err == nil {
		t.Fatal("a sub-form with no scope was accepted")
	}
}

func TestEnvKept(t *testing.T) {
	keep := []string{"NO_COLOR", "FROSTLINE_UITEST_*", "LANG"}
	for _, c := range []struct {
		name, value string
		want        bool
	}{
		{"NO_COLOR", "1", true}, {"FROSTLINE_UITEST_X", "1", true}, {"FROSTLINE_UITEST", "1", false}, {"PATH", "/x", false},
		{"LANG", "en_US.UTF-8", true}, {"LANG", "/tmp/evil", false}, {"LC_ALL", "C", false}, {"HOME", "/h", false},
	} {
		if got := EnvKept(keep, c.name, c.value); got != c.want {
			t.Errorf("%s=%s: %v, want %v", c.name, c.value, got, c.want)
		}
	}
}
