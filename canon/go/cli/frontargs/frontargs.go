// Package frontargs sends a call that names an argument the catalog marks front (verbs.json `front`) to the code that acts on it
// in the frostline command. The service refuses those arguments (service.SchemaDecoder), so one with no handler here is never
// taken for done, and this package's test fails on it.
package frontargs

import (
	"context"

	"frostline/cli/lookcompare"
	"frostline/schema"
)

// Front is what a handler needs from the command that runs it.
type Front = lookcompare.Front

// Run runs one call in the frostline command and returns its exit code.
type Run func(ctx context.Context, args schema.RawArgs, front *Front) int

type handler struct {
	handles func() []string
	run     Run
}

// handlers is the command's own code, by the verb whose front arguments it consumes.
func handlers() map[string]handler {
	return map[string]handler{"look": {handles: lookcompare.Handles, run: lookcompare.Run}}
}

// Handles lists, by verb, the arguments the frostline command consumes.
func Handles() map[string][]string {
	out := map[string][]string{}
	for verb, h := range handlers() {
		out[verb] = h.handles()
	}
	return out
}

// For is what runs a call of verb in the frostline command. It is nil for a call the service takes: one that names no front
// argument of grammar, and one of a verb with no handler, which the service then refuses.
func For(grammar *schema.Grammar, verb string, args schema.RawArgs) Run {
	if grammar == nil || len(grammar.FrontGiven(args)) == 0 {
		return nil
	}
	return handlers()[verb].run
}
