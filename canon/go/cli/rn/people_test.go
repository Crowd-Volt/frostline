package rn

import (
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// What the box's `up` says of a phone that ends with the agent's session stands in the answer of rn up, also when the app shows an error, and
// in the words for a person.
func TestRnUpSaysThatThePhoneEndsWithTheSession(t *testing.T) {
	quick(t)
	box := newFakeBox(t, true)
	writeFile(t, filepath.Join(box.dir, "up-says"), `{"ok":true,"session":"s-1","ends_with_session":"this device ends"}`)
	port := strconv.Itoa(box.metroTCP)
	if result, code := box.run(t, "up", "MyApp", "--port", port); code != 0 || text(result, "ends_with_session") != "this device ends" {
		t.Errorf("a start: %v (%d)", result, code)
	}
	box.run(t, "down")
	var notes strings.Builder
	env := *box.env
	env.JSON, env.IO.Stderr = false, &notes
	if code, err := Run(t.Context(), &env, []string{"up", "MyApp", "--port", port}); err != nil || code != 0 || !strings.Contains(notes.String(), "\nSession: this device ends\n") {
		t.Errorf("for a person: %q (%d, %v)", notes.String(), code, err)
	}
	box.run(t, "down")
	box.put(t, "logs", redLog)
	box.put(t, "look", expoPage)
	if result, code := box.run(t, "up", "MyApp", "--port", port); code == 0 || text(result, "ends_with_session") != "this device ends" {
		t.Errorf("an app that shows an error: %v (%d)", result, code)
	}
	box.run(t, "down")
}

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
