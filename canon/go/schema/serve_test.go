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
	for name := range cat.Verbs {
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
		if name[0] == '_' && len(got) != 0 && name != "_forward-agent" { // the one step serve carries: the box end of a laptop's forward
			t.Errorf("internal verb %q is served: %v", name, got)
		}
	}
	if top < 50 {
		t.Fatalf("only %d verbs in the catalog", top)
	}
	want := map[string][]string{
		"tap": {"drive"}, "look": {"drive"}, "up": {"drive"}, "app add": {"install"}, "state push": {"install"},
		"app list": {"drive", "install"}, "state list": {"drive"}, "state clear": {"install"}, "state save": {"drive"}, "device list": {"drive"},
		"device rotate": {"drive"}, "device trust": {"admin"}, "device untrust": {"admin"}, "device claim": {"drive"},
		"_forward-agent": {"forward"}, "test": {"admin"}, "test flow": {"drive"}, "net status": {"forward"}, "net forward": {"forward"}, "autopsy": {"drive"}, "net": {"drive"}, "run": {"admin"}, "_blob": {}, "gc": {"admin"},
	}
	for verb, w := range want {
		if got := scopes[verb]; !slices.Equal(got, w) {
			t.Errorf("%s: scopes %v, want %v", verb, got, w)
		}
	}
	// The words that only introduce path verbs are no verbs: serve carries none of them, and a call that names one finds no scope.
	for _, parent := range []string{"app", "state", "device"} {
		if got, ok := scopes[parent]; ok && len(got) != 0 {
			t.Errorf("%s introduces path verbs and is served: %v", parent, got)
		}
	}
}

// A path verb has its own scope: `state` mixes drive (list, save, restore, rm) and install (clear, push), `device` drive and admin.
func TestPathVerbsAreServedByTheirOwnScope(t *testing.T) {
	row := func(scope string, path bool) Verb {
		return Verb{Manifest: json.RawMessage(`{"guard":{"serve_scope":` + scope + `},"path_verb":` + map[bool]string{true: "true", false: "false"}[path] + `}`)}
	}
	cat := &Catalog{Verbs: map[string]Verb{"state": row(`[]`, false), "state list": row(`["drive"]`, true), "state clear": row(`["install"]`, true)}}
	scopes, err := cat.ServeScopes()
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(scopes["state list"], []string{"drive"}) || !slices.Equal(scopes["state clear"], []string{"install"}) || len(scopes["state"]) != 0 {
		t.Fatalf("scopes %v", scopes)
	}
	if !cat.Callable("state list") || cat.Callable("state") {
		t.Fatal("a path verb is callable and the word that introduces it is not")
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

// An action sub-form may carry a scope of its own (it is a key of its own); a form that is not an action ("run -") is served
// as its verb, so a differing one must fail at startup, not be ignored.
func TestServeScopesActionsMayDifferAndOtherFormsMayNot(t *testing.T) {
	row := func(scope string) Verb {
		return Verb{Manifest: json.RawMessage(`{"guard":{"serve_scope":` + scope + `}}`)}
	}
	cat := &Catalog{Verbs: map[string]Verb{"net": row(`["drive"]`), "net probe": row(`["drive"]`), "net status": row(`["forward"]`), "run": row(`["admin"]`), "run -": row(`["admin"]`)}}
	got, err := cat.ServeScopes()
	if err != nil {
		t.Fatalf("an action with another scope: %v", err)
	}
	if _, keyed := got["net probe"]; keyed || !slices.Equal(got["net status"], []string{"forward"}) || !slices.Equal(got["net"], []string{"drive"}) {
		t.Fatalf("scopes %v", got)
	}
	cat.Verbs["run -"] = row(`["drive"]`)
	if _, err := cat.ServeScopes(); err == nil {
		t.Fatal("a form that is not an action, with another scope than its verb, was accepted")
	}
	cat.Verbs["run -"] = Verb{Manifest: json.RawMessage(`{}`)}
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
