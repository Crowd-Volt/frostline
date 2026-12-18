package service

import (
	"fmt"
	"testing"

	"frostline/api/wire"
	"frostline/session"
)

// passCounted is the server's agent session book with the questions put to it one device at a time counted.
type passCounted struct {
	*session.Store
	asked int
}

func (b *passCounted) Owners(device string) []session.ID {
	b.asked++
	return b.Store.Owners(device)
}

func (b *passCounted) Holding(id session.ID, device string) (role, ends string) {
	b.asked++
	return b.Store.Holding(id, device)
}

func (b *passCounted) Client(device string) *session.Client {
	b.asked++
	return b.Store.Client(device)
}

// #3410: the server's one-read lookups (ownerPass, a call's OwnerPass) answer as its per-question ones (holding, agentClient) for
// every device and caller, and ask the book nothing a device at a time; a server with no book has the same answers either way.
func TestTheServersOneReadLookupsAnswerAsItsOwn(t *testing.T) {
	state := t.TempDir()
	open := func() *session.Store {
		store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	account := open()
	for id, named := range map[session.ID]string{"sessa": "", "sessb": "dev-2", "sessn": "solo"} {
		if _, err := account.Start(id, session.StartOptions{Kind: session.KindMCP, Keep: true, Named: named}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := account.Update("sessa", func(r *session.Record) { r.Device, r.Client = "dev-1", &session.Client{Name: "Claude Code"} }); err != nil {
		t.Fatal(err)
	}
	book := &passCounted{Store: open().WithCurrent(func(string) (string, bool) { return "", false })}
	if err := book.ClaimStarted("sessb", &session.Started{Name: "dev-3", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices := []string{"dev-1", "dev-2", "dev-3", "a-sessa", "a-gone", "", "solo", soloStoreKey, "plain"}
	for i := range 50 {
		devices = append(devices, fmt.Sprintf("proof-%04x", i))
	}
	for _, s := range []*Server{{cfg: Config{AgentSessions: book}}, {}} {
		holding, client := s.ownerPass()
		book.asked = 0
		for _, device := range devices {
			for _, caller := range []string{"", "sessa", "sessb", "sessn", "nobody"} {
				gotRole, gotEnds, gotMine := holding(device, caller)
				asked := book.asked
				role, ends, mine := s.holding(device, caller)
				book.asked = asked
				if gotRole != role || gotEnds != ends || gotMine != mine {
					t.Errorf("holding(%q, %q): one read %q %q %v, per question %q %q %v", device, caller, gotRole, gotEnds, gotMine, role, ends, mine)
				}
			}
			got := fmt.Sprintf("%+v", client(device))
			asked := book.asked
			want := fmt.Sprintf("%+v", s.agentClient(device))
			book.asked = asked
			if got != want {
				t.Errorf("client(%q): one read %s, per question %s", device, got, want)
			}
		}
		if book.asked != 0 {
			t.Errorf("the one-read lookups asked the book %d questions a device at a time", book.asked)
		}
	}
	holding, client := (&Server{cfg: Config{AgentSessions: book}}).ownerPass()
	if role, _, mine := holding("dev-3", "sessb"); role != "started" || !mine {
		t.Errorf("holding(dev-3, sessb) = %q %v", role, mine)
	}
	if _, _, mine := holding("dev-1", ""); mine {
		t.Error("a call of no session holds sessa's dev-1")
	}
	if c := client("dev-1"); c == nil || c.Name != "Claude Code" {
		t.Errorf("client(dev-1) = %+v", c)
	}
}

// SEC-3415 FU-1: custody reads the live agent session book on every call, never a book an earlier call read. One server serves
// sessb's look of dev-9 while no session owns it; sessa's run then claims dev-9; sessb's next look is refused (foreign), and the
// device lookup Holds and AgentOwned use now says the device is sessa's.
func TestCustodyReadsTheLiveBookOnEveryCall(t *testing.T) {
	s, book := passServer(t)
	look := &Verb{Name: "look", Guard: Guard{DeviceGate: "owner"}}
	refused := func(id string) bool {
		return s.custodyRefusal(&Caller{RunOwnerOnly: true, Session: id},
			&wire.Call{Verb: "look", Device: "dev-9", Session: id, RunOwnerOnly: true}, look) != nil
	}
	b := &Caller{RunOwnerOnly: true, Session: "sessb"}
	b.SetCustody(s.holding, s.claim, s.launched, s.release)
	a := &Caller{RunOwnerOnly: true, Session: "sessa"}
	a.SetCustody(s.holding, s.claim, s.launched, s.release)
	if refused("sessb") || a.AgentOwned("dev-9") {
		t.Fatal("dev-9 is no session's yet: sessb's look was refused, or it reads as owned")
	}
	if _, _, mine := b.Holds("dev-9"); mine {
		t.Fatal("sessb holds dev-9 before any claim")
	}
	if err := book.ClaimStarted("sessa", &session.Started{Name: "dev-9", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	if !refused("sessb") {
		t.Error("sessb's look of dev-9 after sessa claimed it was not refused: custody read a book from before the claim")
	}
	if refused("sessa") {
		t.Error("sessa's own look of the device it claimed was refused")
	}
	if role, _, mine := a.Holds("dev-9"); role != "started" || !mine {
		t.Errorf("sessa's Holds(dev-9) after its claim = %q %v", role, mine)
	}
	if !b.AgentOwned("dev-9") {
		t.Error("dev-9 does not read as an agent's after sessa's claim")
	}
}

// SEC-3415 FU-2: each listing reads its own book (ownerPass, one per call): a claim between two `device list` calls is in the second.
func TestEachListingReadsItsOwnBook(t *testing.T) {
	s, book := passServer(t)
	firstHolding, _ := s.ownerPass()
	if role, _, mine := firstHolding("dev-9", "sessa"); role != "" || mine {
		t.Fatalf("the first listing reads dev-9 as sessa's (%q) before any claim", role)
	}
	if err := book.ClaimStarted("sessa", &session.Started{Name: "dev-9", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	secondHolding, _ := s.ownerPass()
	if role, _, mine := secondHolding("dev-9", "sessa"); role != "started" || !mine {
		t.Errorf("the second listing reads dev-9 as %q %v for sessa: it reused the first listing's book", role, mine)
	}
	if _, _, mine := secondHolding("dev-9", ""); mine {
		t.Error("the second listing still shows dev-9 to a run of no session")
	}
}

// passServer is a server on a real agent session book (the core's view) where sessa and sessb are connected and own nothing.
func passServer(t *testing.T) (*Server, *session.Store) {
	t.Helper()
	state := t.TempDir()
	open := func() *session.Store {
		store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	for _, id := range []session.ID{"sessa", "sessb"} {
		if _, err := open().Start(id, session.StartOptions{Kind: session.KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	book := open().WithCurrent(func(string) (string, bool) { return "", false })
	return &Server{cfg: Config{AgentSessions: book}}, book
}
