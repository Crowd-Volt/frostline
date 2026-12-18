package service

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service/authz"
	"frostline/session"
)

// SEC-3415 FU-4: when a record folder cannot be listed, custody fails closed. sessb (a token's scope) started dev-9; with the
// scopes folder unreadable, sessa's call on dev-9 is refused, saying the records could not be read, not served as on a device
// no session owns; a call on a device no record names is refused too, and sessa's own a-ID still runs.
func TestCustodyFailsClosedWhenAFolderCannotBeListed(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads a folder of mode 000") // the session package injects EMFILE itself (TestAFolderThatCannotBeListedOwnsEveryDevice)
	}
	state := t.TempDir()
	open := func(scope string) *session.Store {
		store, err := session.Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, session.ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	if _, err := open("").Start("sessa", session.StartOptions{Kind: session.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := open("tok").Start("sessb", session.StartOptions{Kind: session.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	book := open("").WithCurrent(func(string) (string, bool) { return "", false })
	if err := book.ClaimStarted("sessb", &session.Started{Name: "dev-9", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	s := &Server{cfg: Config{AgentSessions: book}}
	if d := custodyOf(s, "sessa", "dev-9"); d == nil {
		t.Fatal("sessa's call on sessb's dev-9 was served while the records read")
	}
	scopes := filepath.Join(state, "sessions", "scopes")
	if err := os.Chmod(scopes, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(scopes, 0o700) }) //nolint:gosec // gives the test's own folder back its mode so its cleanup can remove it
	for _, device := range []string{"dev-9", "dev-free"} {
		d := custodyOf(s, "sessa", device)
		if d == nil {
			t.Fatalf("sessa's call on %s was served with the scopes folder unreadable: custody read it as no session's", device)
		}
		if !strings.Contains(d.Message, "records could not be read") {
			t.Errorf("the refusal of %s says %q, not that the records could not be read", device, d.Message)
		}
	}
	if d := custodyOf(s, "", "dev-9"); d == nil {
		t.Error("a call of no session on dev-9 was served with the scopes folder unreadable")
	}
	if d := custodyOf(s, "sessa", "a-sessa"); d != nil {
		t.Errorf("sessa's call on its own a-ID was refused: %s", d.Message)
	}
	if !errors.Is(s.claim("sessa", &session.Started{Name: "dev-free", Ends: session.EndsSession}), session.ErrUnreadable) {
		t.Error("a claim with the scopes folder unreadable is not ErrUnreadable")
	}
	holding, _ := s.ownerPass()
	if _, _, mine := holding("dev-free", ""); mine {
		t.Error("a listing shows dev-free to a run of no session with the scopes folder unreadable")
	}
}

// SEC-3415 FU-5: a core whose session store could not be opened holds a typed-nil *session.Store (session.AccountBook). Custody,
// the solo check, the device lookups, claims and marks answer without a nil dereference and fail closed.
func TestCustodyOfAStoreThatCouldNotOpenFailsClosed(t *testing.T) {
	var none *session.Store
	s := &Server{cfg: Config{AgentSessions: none}}
	for _, device := range []string{"dev-1", "plain"} {
		d := custodyOf(s, "sessa", device)
		if d == nil || !strings.Contains(d.Message, "records could not be read") {
			t.Errorf("sessa's call on %s with no store: %+v, want the records-unread refusal", device, d)
		}
	}
	if d := custodyOf(s, "sessa", "a-sessa"); d != nil {
		t.Errorf("sessa's call on its own a-ID with no store was refused: %s", d.Message)
	}
	look := &Verb{Name: "look", Guard: Guard{DeviceGate: "owner"}}
	if d := s.custodyRefusal(&Caller{RunOwnerOnly: true}, &wire.Call{Verb: "look", RunOwnerOnly: true}, look); d == nil ||
		!strings.Contains(d.Message, "records could not be read") {
		t.Errorf("a call of no session on the device started without --device, with no store: %+v", d)
	}
	for _, caller := range []string{"", "sessa"} {
		if _, _, mine := s.holding("plain", caller); mine {
			t.Errorf("holding(plain, %q) with no store says mine", caller)
		}
		holding, client := s.ownerPass()
		if _, _, mine := holding("plain", caller); mine {
			t.Errorf("ownerPass holding(plain, %q) with no store says mine", caller)
		}
		if client("plain") != nil {
			t.Error("ownerPass client(plain) with no store")
		}
	}
	if s.startedByAnother("plain") {
		t.Error("startedByAnother(plain) with no store")
	}
	if !errors.Is(s.claim("sessa", &session.Started{Name: "plain"}), session.ErrUnreadable) {
		t.Error("a claim with no store is not ErrUnreadable")
	}
	if !errors.Is(s.markUsed("plain", "sessa"), session.ErrUnreadable) {
		t.Error("a mark with no store is not ErrUnreadable")
	}
	if s.agentClient(ports.SoloDevice) != nil {
		t.Error("an agent client with no store")
	}
}

func custodyOf(s *Server, caller, device string) *authz.Denial {
	look := &Verb{Name: "look", Guard: Guard{DeviceGate: "owner"}}
	return s.custodyRefusal(&Caller{RunOwnerOnly: true, Session: caller},
		&wire.Call{Verb: "look", Device: wire.DeviceID(device), Session: caller, RunOwnerOnly: true}, look)
}
