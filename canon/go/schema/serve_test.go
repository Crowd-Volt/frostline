package schema

import (
	"encoding/json"
	"slices"
	"testing"

	"frostline/domain/waitcond"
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

// A value rule is judged by the verb's own reading of the value, so a rule may only judge a member that has a reader, and may
// only list words that reader answers: an alias listed in verbs.json would never match, while the verb ran the condition.
func TestServePinnedValueRulesNeedAReaderAndItsWords(t *testing.T) {
	catalog := func(verb, flag, words string) *Catalog {
		g := &Grammar{Arguments: []*Argument{{Name: "cond", Flags: []string{"--for"}}, {Name: "tag", Flags: []string{"--tag"}}}}
		man := `{"guard":{"serve_pinned":{"values":{"` + flag + `":` + words + `}}}}`
		return &Catalog{Verbs: map[string]Verb{verb: Verb{Name: verb, Manifest: json.RawMessage(man)}.WithGrammar(g)}}
	}
	for _, c := range []struct {
		verb, flag, words string
		ok                bool
	}{
		{"wait", "--for", `["run-done"]`, true},
		{"wait", "--for", `["file","run-done"]`, true},
		{"wait", "--for", `["job"]`, false},       // an alias: the reader answers run-done
		{"wait", "--for", `["no-such"]`, false},   // not a condition
		{"wait", "--tag", `["run-done"]`, false},  // no reader for the member
		{"other", "--for", `["run-done"]`, false}, // no reader for the verb
	} {
		rules, err := catalog(c.verb, c.flag, c.words).ServePinned()
		if (err == nil) != c.ok {
			t.Errorf("%s %s %s: err %v, want ok=%v", c.verb, c.flag, c.words, err, c.ok)
		}
		if err == nil && len(rules[c.verb].Values) != 1 {
			t.Errorf("%s %s %s: values %v", c.verb, c.flag, c.words, rules[c.verb].Values)
		}
	}
}

// ValueWord reads wait --for as the core's wait does: every spelling of a condition answers the condition.
func TestValueWordReadsAsTheVerbDoes(t *testing.T) {
	cat, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	rules, err := cat.ServePinned()
	if err != nil {
		t.Fatal(err)
	}
	rule := rules["wait"]
	for _, c := range []struct {
		raw, word string
		runs, err bool
	}{
		{`["run-done","r1"]`, "run-done", true, false},
		{`["run-done:r1"]`, "run-done", true, false},
		{`["job","r1"]`, "run-done", true, false},
		{`["run:r1"]`, "run-done", true, false},
		{`["file:/x"]`, "file", true, false},
		{`["up"]`, "ready", true, false},
		{`["run-done"]`, "", false, false}, // the verb refuses it as usage: nothing runs
		{`["no-such"]`, "", false, false},
		{`null`, "", false, false},
		{``, "", false, false},
		{`"file /x"`, "", false, true}, // not a list: the decoder refuses it, serve does not guess
		{`[1]`, "", false, true},
	} {
		word, runs, err := rule.ValueWord("cond", json.RawMessage(c.raw))
		if word != c.word || runs != c.runs || (err != nil) != c.err {
			t.Errorf("%s: %q %v %v, want %q %v err=%v", c.raw, word, runs, err, c.word, c.runs, c.err)
		}
	}
	if _, _, err := rule.ValueWord("timeout", json.RawMessage(`["x"]`)); err == nil {
		t.Error("a member with no reader was read")
	}
}

// Every condition wait knows is classified: refused by wait's serve_pinned rule (for a pinned token, or for every token but an
// admin), or on the list below of conditions any token may wait for. A new condition fails here until it is put on one side.
func TestEveryWaitConditionIsClassified(t *testing.T) {
	// each reads only the call's own device, or whether the box's shared cache is ready: no other device's run, no box path
	anyToken := []string{"first-ui", "ready", "device-gone", "cache-ready", "background-idle", "quiet"}
	cat, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	rules, err := cat.ServePinned()
	if err != nil {
		t.Fatal(err)
	}
	rule := rules["wait"]
	for _, cond := range waitcond.Conditions {
		refused := slices.Contains(rule.Values["cond"], cond) || slices.Contains(rule.Unprivileged["cond"], cond)
		if refused == slices.Contains(anyToken, cond) {
			t.Errorf("wait --for %s: refused by the rule %v, on the any-token list %v: exactly one must hold", cond, refused, !refused)
		}
	}
	for _, cond := range anyToken {
		if !slices.Contains(waitcond.Conditions, cond) {
			t.Errorf("the any-token list names %q, which wait does not know", cond)
		}
	}
}

// A serve_pinned key the reader does not know, or a manifest that does not decode, stops startup: a typo never drops a rule.
func TestServePinnedRefusesAnUnknownKeyOrAnUnreadableManifest(t *testing.T) {
	g := &Grammar{Arguments: []*Argument{{Name: "cond", Flags: []string{"--for"}}}}
	for _, man := range []string{
		`{"guard":{"serve_pinned":{"unprivileged_value":{"--for":["file"]}}}}`,
		`{"guard":{"serve_pinned":{"refuse":true,"flag":["--for"]}}}`,
		`{"guard":`,
		`{"guard":{"serve_pinned":"refuse"}}`,
	} {
		cat := &Catalog{Verbs: map[string]Verb{"wait": Verb{Name: "wait", Manifest: json.RawMessage(man)}.WithGrammar(g)}}
		if _, err := cat.ServePinned(); err == nil {
			t.Errorf("%s: read without an error", man)
		}
	}
	for _, man := range []string{``, `{}`, `{"guard":{}}`, `{"guard":{"serve_pinned":null}}`} {
		cat := &Catalog{Verbs: map[string]Verb{"wait": Verb{Name: "wait", Manifest: json.RawMessage(man)}.WithGrammar(g)}}
		if rules, err := cat.ServePinned(); err != nil || len(rules) != 0 {
			t.Errorf("%q: %v %v, want no rule and no error", man, rules, err)
		}
	}
}
