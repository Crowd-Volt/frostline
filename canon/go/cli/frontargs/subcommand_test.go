package frontargs

import (
	"context"
	"encoding/json"
	"testing"

	"frostline/schema"
)

// A handler is found by the parser the call was parsed with, so a front argument on a subcommand that is not a path verb
// (`net probe`, called through `net`) reaches its handler, and the verb's other subcommands do not.
func TestAFrontArgumentOnASubcommandReachesItsHandler(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	probe := catalog.Parser("net probe")
	if probe == nil {
		t.Fatal("net probe has no grammar")
	}
	for _, a := range probe.Arguments {
		if a.Name == "contains" {
			a.Front = true
		}
	}
	ran := 0
	hs := map[string][]handler{"net probe": {{
		handles: func() []string { return []string{"contains"} },
		run:     func(context.Context, schema.RawArgs, *Front) int { ran++; return 0 },
	}}}
	call := schema.RawArgs{"action": json.RawMessage(`"probe"`), "url": json.RawMessage(`"https://x"`), "contains": json.RawMessage(`"ok"`)}
	run := forIn(hs, &catalog, "net probe", call)
	if run == nil {
		t.Fatal("net probe --contains, marked front, is not sent to the net probe handler")
	}
	if run(context.Background(), call, nil); ran != 1 {
		t.Fatal("the handler did not run")
	}
	delete(call, "contains")
	if forIn(hs, &catalog, "net probe", call) != nil {
		t.Fatal("a net probe call without --contains is the service's")
	}
}
