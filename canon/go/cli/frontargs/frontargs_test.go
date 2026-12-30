package frontargs_test

import (
	"encoding/json"
	"maps"
	"slices"
	"strings"
	"testing"

	"frostline/cli/argparse"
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
	for parser, names := range got {
		// the command reaches a handler only on a verb it parses and calls itself (a subcommand through its verb), with the
		// parser's arguments: a parser with subcommands of its own gets them, never the front arguments
		if status, _ := schema.CoreRoute(routeOf(&catalog, parser)); status != schema.RoutePublic {
			t.Errorf("%s is not called by the Go command (route %q): its handler never runs", parser, status)
		}
		grammar := catalog.Parser(parser)
		if grammar == nil || slices.ContainsFunc(grammar.Arguments, func(a *schema.Argument) bool { return a.Action == "subparsers" }) {
			t.Fatalf("%s has no grammar of its own without subcommands", parser)
		}
		for _, name := range names {
			if frontargs.For(&catalog, argparse.Result{Verb: parser, Args: schema.RawArgs{name: json.RawMessage(`"x"`)}}) == nil {
				t.Errorf("%s %s is not sent to its handler", parser, name)
			}
		}
	}
}

// routeOf is the verb that carries a call of parser to the core, as cmd/frostline callCore routes it: the parser itself when a
// caller can name it (a verb or a path verb), else its first word (`net` for `net probe`).
func routeOf(catalog *schema.Catalog, parser string) string {
	if catalog.Callable(parser) {
		return parser
	}
	route, _, _ := strings.Cut(parser, " ")
	return route
}

func TestACallWithoutAFrontArgumentIsTheServices(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, args := range []string{`{}`, `{"compare":null,"mask":null,"labels":50,"image":false}`, `{"raw":true}`} {
		var raw schema.RawArgs
		if err := json.Unmarshal([]byte(args), &raw); err != nil {
			t.Fatal(err)
		}
		if frontargs.For(&catalog, argparse.Result{Verb: "look", Args: raw}) != nil {
			t.Errorf("look %s was taken from the service", args)
		}
	}
}

// `test xctest` without a word of a split run is the service's call, as it was before there was one: also with the names of single
// tests, which the service reads.
func TestAPlainTestRunIsTheServicesCall(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	plain := []string{"test", "xctest", "/p/Demo.xctestrun", "--target", "Demo", "--minutes", "5", "--junit", "/tmp/j.xml", "--only", "A/testOne"}
	for _, more := range [][]string{nil, {"--devices", "2"}, {"--shard", "1/2"}, {"--timings", "/tmp/s.json"}, {"--output", "/tmp/o"}} {
		parsed, err := argparse.Parse(&catalog, append(slices.Clone(plain), more...), argparse.Options{})
		if err != nil {
			t.Fatal(err)
		}
		if front := frontargs.For(&catalog, parsed) != nil; front != (more != nil) {
			t.Errorf("%q: the front runs it: %v", more, front)
		}
	}
}
