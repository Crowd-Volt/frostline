package rn

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// Expo Go's page stands there for another reason than the error in the app's log, which was mended an hour ago: the page says its own.
func TestAnOldErrorIsNotTheReasonOfExpoGosPage(t *testing.T) {
	quick(t)
	box := newFakeBox(t, true)
	box.put(t, "logs", redLog)
	box.put(t, "look", `{"ok":true,"labels":[{"label":"10:27"},{"label":"There was a problem running \"fern\"."},{"label":"Could not connect to the server."},{"label":"Try again"},{"label":"Go home"}]}`)
	result, _ := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
	defer box.run(t, "down")
	if said := text(result, "message"); ok(result) || strings.Contains(said, "TypeError") || !strings.Contains(said, "Could not connect to the server") {
		t.Errorf("the page says that it could not connect, the answer: %v", result)
	}
}

// A screen that stands still and says in words that more is to come: the wait goes on. The label comes a second later, many times as long as the
// wait for a still screen.
func TestALabelThatIsStillToCome(t *testing.T) {
	quick(t)
	for _, look := range []string{"Loading messages", "Syncing…", "Getting things ready…", "Setting up your account...", "Your messages are loading…", "Signing you in…"} {
		box := newFakeBox(t, false)
		box.put(t, "wait-miss", "")
		box.put(t, "look", `{"ok":true,"labels":[{"label":"10:27"},{"label":"`+look+`"}]}`)
		time.AfterFunc(time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
		seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in"})
		if !seen.found {
			t.Errorf("%q: %s", look, seen.missing("Sign in"))
		}
	}
}

// What must not read as "more is to come", or every wrong label waits its minute again.
func TestGoesOnIsNotEveryScreen(t *testing.T) {
	for _, label := range []string{"Search…", "Type a message…", "Add a comment...", "Email address", "Continue", "Settings", "Downloads", "Nothing here yet", "Morning run", "King…", "Shopping list", "Checking account"} {
		if goesOn([]string{label}) {
			t.Errorf("%q says that more is to come", label)
		}
	}
	for _, label := range []string{"Loading", "Syncing…", "Getting things ready…", "Setting up your account...", "Your messages are loading…", "Signing you in…"} {
		if !goesOn([]string{label}) {
			t.Errorf("%q does not say that more is to come", label)
		}
	}
}

// "Error" alone is a label of many screens: a message that short says nothing of what the screen shows.
func TestAShortMessageIsNotTakenForTheScreens(t *testing.T) {
	for message, want := range map[string]bool{"Error": false, "Error\nat App.tsx": false, "Cannot read x": true, notReadyPrefix + "Cannot read x": true, "": false} {
		if got := shows([]string{"10:27", "Error", "Cannot read x"}, message); got != want {
			t.Errorf("%q: %v", message, got)
		}
	}
}

// An error that the app caught and logged is no error of its screen, also when the screen says it in a line of its own: the app goes on.
func TestAnErrorThatTheAppCaughtIsNotItsEnd(t *testing.T) {
	quick(t)
	box := newFakeBox(t, true)
	for _, level := range []string{"error", "fatal"} {
		row := `"level":"` + level + `","kind":"js-error","label":"Could not load the feed","message":"Could not load the feed"}]}`
		box.put(t, "look", `{"ok":true,"labels":[{"label":"Home"},{`+row)
		box.put(t, "logs", `{"ok":true,"lines":[{"t":101.5,`+row)
		result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
		if caught := level == "error"; ok(result) != caught || (code == 0) != caught {
			t.Errorf("%s: exit %d, %v", level, code, result)
		}
	}
	box.run(t, "down")
}

// An app has a "Try again" of its own; only Expo Go's page has the title and both buttons.
func TestAnAppsOwnTryAgainIsNotExpoGosPage(t *testing.T) {
	title := expoErrorTitle + `fern".`
	for _, labels := range [][]string{{"No connection", expoTryAgain}, {"No connection", expoTryAgain, expoGoHome}, {title, expoTryAgain}, {title, expoGoHome}, nil} {
		if expoErrorPage(labels) {
			t.Errorf("%q is taken for Expo Go's page", labels)
		}
	}
	if !expoErrorPage([]string{"10:27", title, "Something went wrong.", expoTryAgain, expoGoHome}) {
		t.Error("Expo Go's page is not known")
	}
}

// The error is not mended: Expo Go's page is there again after the tap. It is tapped once, and the answer comes.
func TestReloadTapsAPageThatStaysOnlyOnce(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", "")
	box.put(t, "look", expoPage)
	keeper := &fakeKeeper{box: box, app: expoGoPrefix + "58", bundle: func(*fakeKeeper) string {
		box.put(t, "wait-miss", "")
		return "loaded"
	}}
	result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 5*time.Second)
	if err != nil || ok(result) || keeper.taps() != 1 {
		t.Errorf("%v, %v: %d taps", result, err, keeper.taps())
	}
}
