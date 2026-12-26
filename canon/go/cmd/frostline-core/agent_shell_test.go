package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
	agentsession "frostline/session"
)

// shellBox is a gate box whose caller, the test's own process, is a command of the own shell of agent session A's agent.
func shellBox(t *testing.T) *gateBox {
	t.Helper()
	var g *gateBox
	g = newGateBox(t, func(cfg *service.Config) {
		cfg.ShellOf = func(pid int) *agentsession.Record {
			if pid != os.Getpid() {
				t.Errorf("asked of process %d, not of the caller's %d", pid, os.Getpid())
			}
			return g.agents.Read(sessionA)
		}
	})
	agentBook(t, g)
	if _, err := g.agents.Start(sessionA, agentsession.StartOptions{Kind: agentsession.KindMCP, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	return g
}

// Who may drive whose device once the core knows an agent's shell by its process, that could not before: nobody but that shell, and it
// only its own agent's device. For every verb the core serves and every kind of device, a script the shell runs (`frostline run`) is
// let through wherever it was as a run of no session, and beyond that on its session's own device alone; and a plain command of the
// shell is a person's, refused nowhere.
func TestAnAgentsShellReachesItsOwnSessionsDeviceAndNothingElseNew(t *testing.T) {
	const ownOfA = "a-" + sessionA
	devices := []string{ownOfA, deviceOfB, deviceOfC, deviceOfK, unownedDevice, ""}
	g := shellBox(t)
	seen := 0
	for _, native := range g.registry.Verbs() {
		if authz.InternalStep(native.Name) {
			continue
		}
		seen++
		args := string(minimalArguments(t, native.Name))
		refused := func(device, session string) bool {
			c := agentCall(native.Name, device, args, session, wire.OriginCodeMode)
			r := g.send(t, native.Name, &c)
			return custodyRefused(r) || strings.Contains(r.out+r.errText, soloRefusal)
		}
		for _, device := range devices {
			before, after := refused(device, ""), refused(device, sessionA)
			if after && !before {
				t.Errorf("%s on %q: a script of the shell reached it as no session's and is refused as its agent's", native.Name, device)
			}
			if before && !after && device != ownOfA {
				t.Errorf("%s on %q: a script of the shell reaches a device that is not its agent's and could not before", native.Name, device)
			}
			plain := call(native.Name, device, args, nil)
			plain.Session = sessionA
			if r := g.send(t, native.Name, &plain); custodyRefused(r) {
				t.Errorf("%s on %q: a plain command of the shell is refused: %s", native.Name, device, r.out+r.errText)
			}
		}
		if !strings.HasPrefix(native.Name, "_") && !service.DeviceFree(native.Name) && refused(ownOfA, sessionA) {
			t.Errorf("%s: a script of the agent's shell is refused its own session's device", native.Name)
		}
	}
	if seen < 40 {
		t.Fatalf("only %d verbs were seen", seen)
	}
}

// The same session named in the environment of a process that is not of that agent's shell changes nothing: the core goes by the
// process. Only a script the shell runs reaches the device started without --device.
func TestASessionThatSomebodyNamesIsNoShell(t *testing.T) {
	g := newGateBox(t, func(cfg *service.Config) { cfg.ShellOf = func(int) *agentsession.Record { return nil } })
	agentBook(t, g)
	if refused, ran, text := soloSend(t, g, "look", soloArgs["look"], "", sessionA, true); !refused || ran {
		t.Errorf("a call that only names session A reached the person's device: %s", text)
	}
	g = shellBox(t)
	if refused, _, text := soloSend(t, g, "look", soloArgs["look"], "", sessionA, true); refused {
		t.Errorf("a script of the agent's shell lost the person's device: %s", text)
	}
	if refused, ran, text := soloSend(t, g, "look", soloArgs["look"], "", "other", true); !refused || ran {
		t.Errorf("a call of the shell that names another session reached the person's device: %s", text)
	}
}

// What a command that names no device means in an agent's shell (`_session mine`): the session's own device while it runs, a device a
// person started without a name while only that runs, else the one that ran last.
func TestWhatANamelessCommandMeansInAnAgentsShell(t *testing.T) {
	record := func(id string, up float64, live bool, more string) string {
		state, pid := "ended", 0
		if live {
			state, pid = "ready", os.Getpid()
		}
		return fmt.Sprintf(`{"id":%q,"boot_id":"b","state":%q,"t_up":%g,"supervisor_pid":%d%s}`, id, state, up, pid, more)
	}
	const own = "a-shell"
	for name, c := range map[string]struct {
		docs        map[string]string
		named       string
		means, owns string
		idle        bool
	}{
		"nothing ever ran":                          {idle: true, owns: own},
		"the session's own runs":                    {docs: map[string]string{own: record("r1", 5, true, "")}, means: own, owns: own},
		"a person's runs":                           {docs: map[string]string{sqlite.SoloSession: record("r2", 5, true, ""), own: record("r1", 3, false, "")}, owns: own},
		"a person's runs, the own ran later":        {docs: map[string]string{sqlite.SoloSession: record("r2", 5, true, ""), own: record("r1", 9, false, "")}, owns: own},
		"a person's that took a name runs":          {docs: map[string]string{"d1": record("r2", 5, true, `,"plain_moved":true`), own: record("r1", 9, false, "")}, owns: own},
		"both ended, the own later":                 {docs: map[string]string{sqlite.SoloSession: record("r2", 5, false, ""), own: record("r1", 9, false, "")}, means: own, owns: own, idle: true},
		"both ended, a person's later":              {docs: map[string]string{sqlite.SoloSession: record("r2", 9, false, ""), own: record("r1", 5, false, "")}, owns: own, idle: true},
		"another named device runs":                 {docs: map[string]string{"demo": record("r3", 9, true, "")}, owns: own, idle: true},
		"the server names a device":                 {named: "desk", docs: map[string]string{"desk": record("r4", 9, true, "")}, means: "desk", owns: "desk"},
		"the server names the one without --device": {named: ports.SoloDevice, docs: map[string]string{sqlite.SoloSession: record("r2", 5, true, "")}},
	} {
		t.Run(name, func(t *testing.T) {
			store := testOwners(t)
			for key, doc := range c.docs {
				seedSession(t, store, key, []byte(doc))
			}
			h := sessionVerb(store, t.TempDir(), nil)
			h.Gone = func(doc []byte) bool {
				return !strings.Contains(string(doc), fmt.Sprintf(`"supervisor_pid":%d`, os.Getpid()))
			}
			asked := 0
			h.ShellOf = func(pid int) *agentsession.Record {
				asked = pid
				return &agentsession.Record{ID: "shell", Named: c.named}
			}
			h.Typed = func(pid int) bool { return pid == 77 }
			out, res := sessionCall(t, h.Handle, principal.Principal{Account: "x", PID: 77}, jsonArg(t, map[string]string{"action": "mine"}))
			if out.Code != 0 {
				t.Fatalf("%+v", out)
			}
			text := func(key string) string {
				var s string
				_ = json.Unmarshal(res[key], &s)
				return s
			}
			if text("session") != "shell" || text("device") != c.owns || text("means") != c.means || (string(res["idle"]) == "true") != c.idle {
				t.Errorf("answered %s %s %s %s; want device %q means %q idle %v", res["session"], res["device"], res["means"], res["idle"], c.owns, c.means, c.idle)
			}
			if string(res["typed"]) != "true" {
				t.Errorf("a typed command is answered %s", res["typed"])
			}
			if asked != 77 {
				t.Errorf("asked of process %d, not of the caller", asked)
			}
		})
	}
	h := sessionVerb(testOwners(t), t.TempDir(), nil)
	h.ShellOf = func(int) *agentsession.Record { return nil }
	if out, res := sessionCall(t, h.Handle, principal.Principal{Account: "x", PID: 1}, jsonArg(t, map[string]string{"action": "mine"})); out.Code != 0 || len(res) != 0 {
		t.Errorf("a person's shell is told %v", res)
	}
}
