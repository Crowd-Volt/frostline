package agentdevice

import "testing"

// agent-device has one text for the way on: it holds the command, the other commands and the words, and a refusal whose way on is words says them.
func TestAFailuresWayOnIsWhole(t *testing.T) {
	for answer, want := range map[string]string{
		`{"ok":false,"error":"busy","message":"a person has the controls","hint":"wait until they give them back"}`:                                                    "wait until they give them back",
		`{"ok":false,"error":"timeout","message":"late","next":"frostline --device d1 look","or":["frostline --device d1 relaunch"],"hint":"relaunch keeps its data"}`: "frostline --device d1 look\nor: frostline --device d1 relaunch\nrelaunch keeps its data",
		`{"ok":false,"error":"timeout","message":"late"}`: "",
	} {
		failure := failureOf(Reply{JSON: []byte(answer)})
		if got := failure.hint(); got != want {
			t.Errorf("%s: hint %q, want %q", answer, got, want)
		}
	}
}
