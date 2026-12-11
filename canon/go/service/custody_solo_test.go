package service

import (
	"errors"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service/authz"
	"frostline/session"
)

// soloServer is a server with a real agent session book: sessa names nothing, sessn names solo once named is true.
func soloServer(t *testing.T, named bool) (*Server, *session.Store) {
	t.Helper()
	state := t.TempDir()
	book, err := session.Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return state
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := book.Start("sessa", session.StartOptions{Kind: session.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if named {
		if _, err := book.Start("sessn", session.StartOptions{Kind: session.KindMCP, Keep: true, Named: ports.SoloDevice}); err != nil {
			t.Fatal(err)
		}
	}
	return &Server{cfg: Config{AgentSessions: book.WithCurrent(func(string) (string, bool) { return "", false })}}, book
}

// soloRefused is custody's answer to an agent's (RunOwnerOnly) look of session on device.
func soloRefused(s *Server, id, device string) *authz.Denial {
	look := &Verb{Name: "look", Guard: Guard{DeviceGate: "owner"}}
	return s.custodyRefusal(&Caller{RunOwnerOnly: true, Session: id},
		&wire.Call{Verb: "look", Device: wire.DeviceID(device), Session: id, RunOwnerOnly: true}, look)
}

// SEC-2584 L1, L2: an agent's claim of the session started without --device (its up naming no device) records nothing and only
// checks again, under the account's claims lock, that its session names it: a session that does not is refused, so an agent never
// starts it and never comes to hold it by starting it.
func TestAnAgentsClaimOfTheSoloSessionOnlyChecksThatItNamesIt(t *testing.T) {
	t.Parallel()
	s, book := soloServer(t, true)
	if err := s.claim("sessn", &session.Started{Name: "", Ends: session.EndsSession}); err != nil {
		t.Fatalf("the session that names solo was refused its claim: %v", err)
	}
	if err := s.claim("sessa", &session.Started{Name: "", Ends: session.EndsSession}); !errors.Is(err, session.ErrNotNamed) {
		t.Fatalf("a session that does not name solo claimed it: %v", err)
	}
	for _, id := range []session.ID{"sessa", "sessn"} {
		if record := book.Read(id); record == nil || len(record.Devices) != 0 {
			t.Fatalf("a claim of the solo session was recorded as started: %+v", record)
		}
	}
	c := &Caller{RunOwnerOnly: true, Session: "sessa"}
	c.SetCustody(s.holding, s.claim, s.launched, s.release)
	if _, f := c.ClaimStarted("", false); f == nil || f.Class != ClassPermission {
		t.Fatalf("an agent's up of the solo session its session does not name was not refused: %+v", f)
	}
}

// SEC-2584 M2 and root's rule: custody of the session started without --device by every name it has. An agent session reaches it
// only while it names it; a call of no agent session (the person's own script run from a shell) reaches it while no agent
// session names it.
func TestTheSoloSessionIsReachedOnlyByTheSessionThatNamesIt(t *testing.T) {
	t.Parallel()
	free, _ := soloServer(t, false)
	named, _ := soloServer(t, true)
	for _, device := range []string{"", ports.SoloDevice, soloStoreKey} {
		if soloRefused(free, "sessa", device) == nil {
			t.Errorf("by %q: an agent session that does not name solo reached it", device)
		}
		if d := soloRefused(free, "", device); d != nil {
			t.Errorf("by %q: a call of no agent session was refused while no session names solo: %s", device, d.Message)
		}
		if d := soloRefused(named, "sessn", device); d != nil {
			t.Errorf("by %q: the session that names solo was refused: %s", device, d.Message)
		}
		if soloRefused(named, "", device) == nil {
			t.Errorf("by %q: a call of no agent session reached solo while an agent session names it", device)
		}
		if soloRefused(named, "sessa", device) == nil {
			t.Errorf("by %q: another agent session reached solo", device)
		}
	}
}

// A person's write of the saved data of the session started without --device (state restore or clear naming no device) ends
// agent sessions' ended claims of it, as for a named device (REVIEW-2008d N5): the release goes to the book, which keeps it as solo.
func TestAPersonsWriteOfTheSoloSessionReleasesItsClaims(t *testing.T) {
	t.Parallel()
	var released []string
	c := &Caller{}
	c.SetCustody(nil, nil, nil, func(device string) error { released = append(released, bookName(device)); return nil })
	if err := c.PersonWrote(""); err != nil || len(released) != 1 || released[0] != ports.SoloDevice {
		t.Fatalf("a person's write of the session started without --device released %v (%v)", released, err)
	}
}
