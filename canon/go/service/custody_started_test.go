package service

import (
	"strings"
	"testing"
	"unicode/utf8"

	"frostline/ports"
	"frostline/session"
)

// A refusal says how a person frees a device only when another session's run started it. A device a session was only given by name, or
// that no session holds, is nobody's to free that way: `up` or `state clear` there would take the person's own data.
func TestOnlyADeviceARunStartedIsSaidToBeAPersonsToFree(t *testing.T) {
	t.Parallel()
	s, book := soloServer(t, false)
	if _, err := book.Start("sessd", session.StartOptions{Kind: session.KindMCP, Keep: true, Named: "desk"}); err != nil {
		t.Fatal(err)
	}
	long := strings.Repeat("n", 16) // the longest name there is
	for _, name := range []string{"phone", long} {
		if err := s.claim("sessa", &session.Started{Name: name, Ends: session.EndsSession}); err != nil {
			t.Fatal(err)
		}
	}
	if d := soloRefused(s, "sessb", long); d == nil {
		t.Fatal("another session's look of the long name was let through")
	} else if n := utf8.RuneCountInString(d.Step.Said("").Hint); n > 400 { // runverbs' nextMax: a script gets nothing of a longer one
		t.Errorf("the next step has %d characters", n)
	}
	const frees = "Only a person can free it"
	for device, want := range map[string]bool{"phone": true, "desk": false, "nobodys": false, ports.SoloDevice: false, session.DeviceOf("sessa"): false} {
		if got := s.startedByAnother(device); got != want {
			t.Errorf("startedByAnother(%s) = %v, want %v", device, got, want)
		}
	}
	for device, want := range map[string]bool{"phone": true, "desk": false} {
		d := soloRefused(s, "sessb", device)
		if d == nil {
			t.Fatalf("another session's look of %s was let through", device)
		}
		if said := d.Step.Said(""); said.Next != "" || strings.Contains(said.Hint, frees) != want {
			t.Errorf("%s: %+v, want the way to free it: %v", device, said, want)
		}
	}
	if s := (&Server{}); s.startedByAnother("phone") {
		t.Error("a server with no session book knows who started a device")
	}
}
