package callerio

import (
	"encoding/json"
	"testing"

	"frostline/schema"
)

// `forward agent` is the laptop's frame stream to the box end of a forward: pings, OPENED and the carried bytes travel as the call's
// standard input. A catalog that says the verb reads none starves the box end after its hello: the app's connection is accepted and
// never answered, the forward ends `client-silent` after 75 s, and `rn up` shows "Could not load the manifest from Metro" (agent
// eval task 42, main 8fc44b7fc, #1829 had dropped `forward` from the guard's stdin verbs).
func TestForwardAgentStreamsTheLaptopsFrames(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	// The front names the verb by its first word: `forward agent` is the verb `forward` with action agent.
	if !StreamsInput(&catalog, "forward", json.RawMessage(`{"action":"agent","id":"rn-8081","port":8081}`)) {
		t.Fatal("forward agent does not carry the caller's stdin: the box end would hear nothing after its hello")
	}
	for _, action := range []string{"ls", "address"} {
		if StreamsInput(&catalog, "forward", json.RawMessage(`{"action":"`+action+`"}`)) {
			t.Fatalf("forward %s reads no stdin", action)
		}
	}
}
