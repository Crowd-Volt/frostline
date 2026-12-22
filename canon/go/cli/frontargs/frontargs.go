// Package frontargs sends a call that names an argument the catalog marks front (verbs.json `front`) to the code that acts on it
// in the frostline command. The service refuses those arguments (service.SchemaDecoder), so one with no handler here is never
// taken for done, and this package's test fails on it.
package frontargs

import (
	"context"
	"slices"

	"frostline/cli/argparse"
	"frostline/cli/lookaudit"
	"frostline/cli/lookcall"
	"frostline/cli/lookcompare"
	"frostline/schema"
)

// Front is what a handler needs from the command that runs it.
type Front = lookcall.Front

// Run runs one call in the frostline command and returns its exit code.
type Run func(ctx context.Context, args schema.RawArgs, front *Front) int

type handler struct {
	handles func() []string
	run     Run
}

// handlers is the command's own code, by the parser whose front arguments it consumes: a verb, a path verb (`state clear`) or a
// subcommand (`net probe`), as catalog.Parser names it. A parser with more than one asks them in order: a call that names the
// arguments of two goes to the first, which refuses the other's.
func handlers() map[string][]handler {
	return map[string][]handler{"look": {
		{handles: lookaudit.Handles, run: lookaudit.Run},
		{handles: lookcompare.Handles, run: lookcompare.Run},
	}}
}

// Handles lists, by parser, the arguments the frostline command consumes.
func Handles() map[string][]string {
	out := map[string][]string{}
	for verb, each := range handlers() {
		for _, h := range each {
			out[verb] = append(out[verb], h.handles()...)
		}
	}
	return out
}

// For is what runs a parsed call in the frostline command. The parser it was parsed with (parsed.Verb) decides: its grammar says which
// arguments are front and its name finds the handler, so a subcommand's (`net probe`, called through `net`) is found too. It is
// nil for a call the service takes: one that names no front argument, and one of a parser with no handler, which the service
// then refuses.
func For(catalog *schema.Catalog, parsed argparse.Result) Run {
	return forIn(handlers(), catalog, parsed.Verb, parsed.Args)
}

func forIn(hs map[string][]handler, catalog *schema.Catalog, parser string, args schema.RawArgs) Run {
	grammar := catalog.Parser(parser)
	if grammar == nil {
		return nil
	}
	given := grammar.FrontGiven(args)
	for _, h := range hs[parser] {
		if slices.ContainsFunc(given, func(a *schema.Argument) bool { return slices.Contains(h.handles(), a.Name) }) {
			return h.run
		}
	}
	return nil
}
