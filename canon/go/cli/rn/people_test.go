package rn

import (
	"strconv"
	"strings"
	"testing"
)

// In a terminal rn up says what a person can use and prints no JSON; a refusal looks as the front's own do.
func TestRnPrintsForPeopleInATerminal(t *testing.T) {
	box := newFakeBox(t, false)
	call := func(args ...string) (stdout, stderr string, code int) {
		var out, notes strings.Builder
		env := *box.env
		env.JSON, env.IO.Stdout, env.IO.Stderr = false, &out, &notes
		code, err := Run(t.Context(), &env, args)
		if err != nil {
			t.Fatal(err)
		}
		return out.String(), notes.String(), code
	}
	out, notes, code := call("reload")
	if code != 1 || out != "" || !strings.HasPrefix(notes, "x No RN session is running") || !strings.Contains(notes, "\n  Next:  ") {
		t.Fatalf("a refusal: %q %q (%d)", out, notes, code)
	}
	port := strconv.Itoa(box.metroTCP)
	if out, notes, code = call("up", "MyApp", "--port", port); code != 0 || out != "" || !strings.Contains(notes, "is ready.\n") {
		t.Fatalf("up: %q %q (%d)", out, notes, code)
	}
	if out, _, code = call("status"); code != 0 || !strings.HasPrefix(out, "{") { // what it shows is the answer itself
		t.Fatalf("status: %q (%d)", out, code)
	}
	if out, _, code = call("down"); code != 0 || out != "Stopped.\n" {
		t.Fatalf("down: %q (%d)", out, code)
	}
}
