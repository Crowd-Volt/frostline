package service_test

import (
	"encoding/json"
	"errors"
	"maps"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/schema"
	"frostline/service"
)

// frontSample is a value a caller could give the argument.
func frontSample(a *schema.Argument) string {
	value := map[string]string{"int": `3`, "float": `0.5`}[a.Type]
	switch {
	case a.Action == "storetrue":
		return `true`
	case value == "":
		value = `"x"`
	}
	if a.Action == "append" {
		return "[" + value + "]"
	}
	return value
}

// refusedAsFront decodes one call and says whether the service refused it as naming a front argument: a usage failure that says
// what, why and what to do next.
func refusedAsFront(t *testing.T, catalog *schema.Catalog, verb string, call schema.RawArgs) bool {
	t.Helper()
	raw, err := json.Marshal(call)
	if err != nil {
		t.Fatal(err)
	}
	decode := service.SchemaDecoder(catalog, verb)
	if decode == nil {
		t.Fatalf("%s is not a verb a caller can name: decode its call through the verb that routes it", verb)
	}
	_, err = decode(raw)
	if err == nil {
		return false
	}
	var failure *service.Failure
	if !errors.As(err, &failure) {
		t.Fatalf("%s %s: %v", verb, raw, err)
	}
	if failure.Class != service.ClassUsage || failure.Message == "" || failure.Why == "" || !strings.HasSuffix(failure.Said().Next, " --help") || failure.Said().Hint == "" || failure.Text("why") != failure.Why {
		t.Errorf("%s %s: refused without what, why and next: %+v", verb, raw, failure)
	}
	return true
}

// routed is how the frostline command calls the catalog row verb (cmd/frostline callCore): a verb or path verb as itself, any
// other row ("net probe") through its first word, with each parent's subcommand argument naming the next word. A word that is
// a flag ("test xctest --headless") names a form of the row, not a subcommand.
func routed(t *testing.T, catalog *schema.Catalog, verb string) (string, schema.RawArgs) {
	t.Helper()
	call := schema.RawArgs{}
	route := verb
	if !catalog.Callable(verb) {
		route, _, _ = strings.Cut(verb, " ")
	}
	parent := route
	for _, word := range strings.Fields(strings.TrimPrefix(verb, route)) {
		if strings.HasPrefix(word, "-") {
			break
		}
		grammar := catalog.Parser(parent)
		if grammar == nil {
			t.Fatalf("%s: %s has no grammar", verb, parent)
		}
		index := slices.IndexFunc(grammar.Arguments, func(a *schema.Argument) bool { return a.Action == "subparsers" })
		if index < 0 {
			t.Fatalf("%s: %s has no subcommands", verb, parent)
		}
		call[grammar.Arguments[index].Name] = json.RawMessage(strconv.Quote(word))
		parent += " " + word
	}
	return route, call
}

// The frostline command acts on an argument the catalog marks front (verbs.json `front`); the service never does. A service that
// ran the call without it would exit 0, which reads as done (`look --compare` as a passed compare), so it refuses each one.
func TestServiceRefusesEveryFrontArgument(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	found := 0
	for _, verb := range slices.Sorted(maps.Keys(catalog.Verbs)) {
		grammar := catalog.Parser(verb)
		if grammar == nil {
			continue
		}
		for _, argument := range grammar.Arguments {
			if !argument.Front {
				continue
			}
			found++
			route, call := routed(t, &catalog, verb)
			call[argument.Name] = json.RawMessage(frontSample(argument))
			if !refusedAsFront(t, &catalog, route, call) {
				t.Errorf("%s %s was accepted", verb, argument.DisplayName())
			}
		}
	}
	if found == 0 {
		t.Fatal("the catalog marks no argument front")
	}
}

// The refusal comes from the mark, not from a list of names: an argument marked front on any other verb, a path verb or a
// subcommand is refused the day it is marked, and a value the parser fills in on its own is not.
func TestServiceRefusesAFrontMarkOnAnyVerb(t *testing.T) {
	for _, tc := range []struct {
		parser, argument, verb, named, unnamed string
	}{
		{"tap", "text", "tap", `{"text":"OK"}`, `{"text":null,"x":1,"y":2}`},
		{"tap", "contains", "tap", `{"contains":true,"text":"OK"}`, `{"contains":false,"text":"OK"}`},
		{"state clear", "keep_keychain", "state clear", `{"keep_keychain":true}`, `{"keep_keychain":false}`},
		{"net probe", "contains", "net", `{"action":"probe","url":"https://x","contains":"ok"}`, `{"action":"probe","url":"https://x"}`},
	} {
		catalog, err := schema.Commands()
		if err != nil {
			t.Fatal(err)
		}
		grammar := catalog.Parser(tc.parser)
		if grammar == nil {
			t.Fatalf("%s has no grammar", tc.parser)
		}
		index := slices.IndexFunc(grammar.Arguments, func(a *schema.Argument) bool { return a.Name == tc.argument })
		if index < 0 {
			t.Fatalf("%s has no argument %s", tc.parser, tc.argument)
		}
		grammar.Arguments[index].Front = true
		for text, want := range map[string]bool{tc.named: true, tc.unnamed: false} {
			var call schema.RawArgs
			if err := json.Unmarshal([]byte(text), &call); err != nil {
				t.Fatal(err)
			}
			if got := refusedAsFront(t, &catalog, tc.verb, call); got != want {
				t.Errorf("%s %s with %s marked front: refused %v, want %v", tc.verb, text, tc.argument, got, want)
			}
		}
	}
}
