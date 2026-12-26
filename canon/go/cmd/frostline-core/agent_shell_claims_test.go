package main

import (
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
	agentsession "frostline/session"
)

// What an `up` takes for a session, by who types it: a command of the agent's own shell makes a new phone its session's until a down; one that
// only names the session in its environment, and a person's, make it nobody's; and none takes a phone of another session. The agent that goes
// leaves the phone, and it is nobody's again.
func TestWhatAnUpTakesForASession(t *testing.T) {
	g := shellBox(t)
	live := map[string]bool{}
	book := g.agents.WithCurrent(func(device string) (string, bool) { return "run-" + device, live[device] })
	caller := func(session string, script, shell bool) *service.Caller {
		c := service.NewCaller(principal.Principal{Account: "x"}, wire.OriginCLI, script, false, session)
		c.SetCustody(func(device, caller string) (role, ends string, mine bool) {
			if caller == "" {
				return "", "", len(book.Owners(device)) == 0
			}
			role, ends = book.Holding(agentsession.ID(caller), device)
			return role, ends, role != ""
		}, func(caller string, s *agentsession.Started) error {
			return book.ClaimStarted(agentsession.ID(caller), s)
		},
			func(device, caller, run string) error { return book.Launched(agentsession.ID(caller), device, run) }, nil)
		c.SetShell(func() *agentsession.Record {
			if !shell {
				return nil
			}
			return g.agents.Read(sessionA)
		})
		return &c
	}
	for _, c := range []struct {
		name, device, session  string
		ends                   string // what the session then holds it until, "" when it holds nothing
		script, shell, refused bool
	}{
		{name: "a plain command of the agent's shell", device: "one", session: sessionA, shell: true, ends: agentsession.EndsDown},
		{name: "a script that the shell runs", device: "two", session: sessionA, script: true, shell: true, ends: agentsession.EndsDown},
		{name: "an execute of the session", device: "three", session: sessionA, script: true, ends: agentsession.EndsSession},
		{name: "a plain command that only names the session", device: "four", session: sessionA},
		{name: "a person", device: "five"},
		{name: "the shell, on another session's own phone", device: deviceOfB, session: sessionA, shell: true, refused: true},
		{name: "the shell, on a phone that another session's record names", device: deviceOfC, session: sessionA, shell: true, refused: true},
	} {
		who := caller(c.session, c.script, c.shell)
		_, f := who.ClaimStarted(c.device, false)
		live[c.device] = true
		if err := who.Launched(c.device, "run-"+c.device); err != nil {
			t.Fatal(err)
		}
		if _, ends := book.Holding(sessionA, c.device); ends != c.ends || c.refused != (f != nil) {
			t.Errorf("%s: A holds it until %q, refused %v; want %q, %v", c.name, ends, f, c.ends, c.refused)
		}
	}
	for device, want := range map[string]bool{"one": true, "four": false} {
		if own, known := caller(sessionA, false, true).Owns(device); own != want || !known {
			t.Errorf("A reads %s as its own: %v, known %v", device, own, known)
		}
	}
	if own, known := caller("", false, false).Owns("one"); own || known {
		t.Error("a person's shell is told whose the phone is")
	}
	for shell, want := range map[bool]bool{true: true, false: false} { // the list of a script: the shell's shows a phone of no session, an execute's does not
		if _, _, mine := caller(sessionA, true, shell).Holds("four"); mine != want {
			t.Errorf("shell %v: a script lists a phone of no session: %v", shell, mine)
		}
	}
	if _, _, mine := caller("other", true, false).Holds("one"); mine {
		t.Error("another session's script reaches it")
	}
	if err := book.ClaimStarted(sessionA, &agentsession.Started{Name: "down", Ends: agentsession.EndsDown, Launch: "l"}); err != nil {
		t.Fatal(err)
	}
	live["down"] = true
	if err := book.Launched(sessionA, "down", "run-down"); err != nil {
		t.Fatal(err)
	}
	if live["down"] = false; len(book.Owners("down")) != 0 {
		t.Error("the phone went down, and it is still the session's")
	}
	if _, err := g.agents.Update(sessionA, func(r *agentsession.Record) { r.PIDStart = new(int64) }); err != nil { // its server's process is gone
		t.Fatal(err)
	}
	if owners := book.Owners("one"); len(owners) != 0 {
		t.Errorf("the agent has gone, and its shell's phone is still %v's", owners)
	}
	if owners := book.Owners("three"); len(owners) != 1 {
		t.Errorf("the phone that ends with the session is %v's", owners)
	}
}
