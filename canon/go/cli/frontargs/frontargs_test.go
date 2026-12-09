package frontargs_test

import (
	"encoding/json"
	"maps"
	"slices"
	"testing"

	"frostline/cli/frontargs"
	"frostline/schema"
)

// marked lists, by parser, the arguments the catalog marks front, sorted.
func marked(catalog *schema.Catalog) map[string][]string {
	out := map[string][]string{}
	add := func(name string, grammar *schema.Grammar) {
		if grammar == nil {
			return
		}
		for _, argument := range grammar.Arguments {
			if argument.Front {
				out[name] = append(out[name], argument.Name)
			}
		}
		slices.Sort(out[name])
	}
	add("", &catalog.Root)
	for name := range catalog.Verbs {
		add(name, catalog.Parser(name))
	}
	for name := range catalog.Uncatalogued {
		add(name, catalog.Parser(name))
	}
	maps.DeleteFunc(out, func(_ string, names []string) bool { return len(names) == 0 })
	return out
}

// An argument marked front (verbs.json) shows in help and parses the day it is marked. Without code here that acts on it, it
// would do nothing: the marks and the handlers are the same set, on every verb.
func TestEveryFrontArgumentHasAHandler(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	want, got := marked(&catalog), frontargs.Handles()
	for _, names := range got {
		slices.Sort(names)
	}
	if len(want) == 0 {
		t.Fatal("the catalog marks no argument front")
	}
	if !maps.EqualFunc(want, got, slices.Equal) {
		t.Fatalf("the catalog marks front %v; the frostline command handles %v", want, got)
	}
	for verb, names := range got {
		// the command reaches a handler only on a verb it parses and calls itself, with all of that verb's arguments
		if status, _ := schema.CoreRoute(verb); status != schema.RoutePublic {
			t.Errorf("%s is not a verb the Go command calls (route %q): its handler never runs", verb, status)
		}
		grammar := catalog.Parser(verb)
		if grammar == nil || slices.ContainsFunc(grammar.Arguments, func(a *schema.Argument) bool { return a.Action == "subparsers" }) {
			t.Fatalf("%s has no grammar of its own without subcommands", verb)
		}
		for _, name := range names {
			if frontargs.For(grammar, verb, schema.RawArgs{name: json.RawMessage(`"x"`)}) == nil {
				t.Errorf("%s %s is not sent to its handler", verb, name)
			}
		}
	}
}

func TestACallWithoutAFrontArgumentIsTheServices(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	look := catalog.Parser("look")
	for _, args := range []string{`{}`, `{"compare":null,"mask":null,"labels":50,"image":false}`, `{"raw":true}`} {
		var raw schema.RawArgs
		if err := json.Unmarshal([]byte(args), &raw); err != nil {
			t.Fatal(err)
		}
		if frontargs.For(look, "look", raw) != nil {
			t.Errorf("look %s was taken from the service", args)
		}
	}
}
