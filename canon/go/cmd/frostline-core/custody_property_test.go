package main

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service/authz"
	agentsession "frostline/session"
)

// The custody property is stated over the registry and the catalog the core really builds (gateBox): an agent's call of agent
// session A never reaches a device agent session B owns, through any verb or any argument. No verb or argument is named here: the
// catalog's reach annotations (verbs.json `reach`, schema.Argument.Reach) say which arguments name what.

const (
	sessionA       = "sessa"   // the run's own agent session
	sessionB       = "sessb"   // another agent session of the same account
	deviceOfB      = "a-sessb" // B's own device, by its name
	sessionC       = "sessc"   // an agent session whose record names a device that is not a-sessc
	deviceOfC      = "named-c" // the device C's record names (`up --device auto` recorded it)
	unownedDevice  = "plain-b" // a device of the account no agent session owns: d.on("plain-b") is another device of A's
	sessionK       = "sessk"   // a `--keep` agent session whose connection is gone
	deviceOfK      = "kept-k"  // a device K's run started and downed before K left: its saved data is K's while K is away
	runOfK         = "run-kept-k"
	custodyRefusal = "an agent acts only on its own session's devices"
	reachRefusal   = "an agent session's call cannot use"
)

func codeModeCall(verb, device, args, session string) wire.Call {
	return agentCall(verb, device, args, session, wire.OriginCodeMode)
}

// agentCall is a call from a process under `frostline mcp` (run_owner_only, as callerio.RequireRunCustody marks it) that declared
// origin: an MCP child also declares ssh_forced or serve when the MCP server's environment carried that marker (REVIEW-2006 G2).
func agentCall(verb, device, args, session string, origin wire.Origin) wire.Call {
	c := call(verb, device, args, nil)
	c.Origin, c.Session, c.RunOwnerOnly = origin, session, true
	return c
}

func custodyRefused(r reply) bool {
	text := r.out + r.errText
	return strings.Contains(text, custodyRefusal) || strings.Contains(text, reachRefusal)
}

// gateRuns is the gate box's runs (service.Sessions): deviceOfK's newest run is K's, ended; no other device runs anything here.
// Its live count cannot be read, as without a Sessions, so no wait is scaled and no box cap is judged.
type gateRuns struct{}

func (gateRuns) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, nil }
func (gateRuns) LiveDevices(context.Context) (int, error) {
	return 0, errors.New("not read in the gate box")
}
func (gateRuns) Current(_ context.Context, device string) (string, bool) {
	if device == deviceOfK {
		return runOfK, false
	}
	return "", false
}
func (gateRuns) PlainDevice(context.Context) (string, error) { return "", nil }

// agentBook gives the gate box an agent session book with C's record naming deviceOfC, and K, a `--keep` session that left,
// whose record holds deviceOfK, started by its run runOfK, which has ended.
func agentBook(t *testing.T, g *gateBox) {
	t.Helper()
	if _, err := g.agents.Start(sessionC, agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := g.agents.Update(sessionC, func(r *agentsession.Record) { r.Device = deviceOfC }); err != nil {
		t.Fatal(err)
	}
	if _, err := g.agents.Start(sessionK, agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil { // no PID: not connected
		t.Fatal(err)
	}
	if _, err := g.agents.Update(sessionK, func(r *agentsession.Record) {
		r.Devices = []agentsession.Started{{Name: deviceOfK, Ends: agentsession.EndsSession, Run: runOfK, Created: r.Created}}
	}); err != nil {
		t.Fatal(err)
	}
}

// Every verb the core serves refuses an agent's call on another agent session's device before its handler runs, whatever origin it
// declared: B's a-ID, the device C's record names, and B's device from a run of no agent session. The same call from the owning session, and on a device
// no session owns, is not refused for custody. Turning the check off for any one verb fails this test.
func TestCodeModeCustodyEveryVerb(t *testing.T) {
	g := newGateBox(t)
	agentBook(t, g)
	seen := 0
	for _, native := range g.registry.Verbs() {
		if authz.InternalStep(native.Name) {
			continue // no caller can name an internal step at all: serveCall refuses it as an unknown command first
		}
		seen++
		args := string(minimalArguments(t, native.Name))
		t.Run(native.Name, func(t *testing.T) {
			for _, refused := range []struct {
				why, device, session string
				origin               wire.Origin
			}{
				{"B's a-ID device", deviceOfB, sessionA, wire.OriginCodeMode},
				{"the device C's record names", deviceOfC, sessionA, wire.OriginCodeMode},
				{"B's device from a run of no session", deviceOfB, "", wire.OriginCodeMode},
				{"B's a-ID device from an MCP child (a flow, a file)", deviceOfB, sessionA, wire.OriginMCP},
				{"B's a-ID device under SSH_ORIGINAL_COMMAND", deviceOfB, sessionA, wire.OriginSSHForced},
				{"B's a-ID device under FROSTLINE_SERVE_CHILD", deviceOfB, sessionA, wire.OriginServe},
				{"the downed device of kept session K, which is away", deviceOfK, sessionA, wire.OriginCodeMode},
			} {
				before := g.spy.ranCount(native.Name)
				c := agentCall(native.Name, refused.device, args, refused.session, refused.origin)
				r := g.send(t, native.Name, &c)
				if !custodyRefused(r) {
					t.Errorf("%s: a Code Mode call on %s was not refused for custody: exit %+v out %q", native.Name, refused.why, r.exit, r.out+r.errText)
				}
				if free := "ask the person to run, in a shell, frostline --device " + refused.device + " up APP"; refused.device == deviceOfK &&
					strings.Contains(r.out+r.errText, custodyRefusal) && !strings.Contains(r.out+r.errText, free) {
					t.Errorf("%s: the refusal on %s does not say how a person frees it: %q", native.Name, refused.why, r.out+r.errText)
				}
				if refused.device != deviceOfK && strings.Contains(r.out+r.errText, "ask the person") {
					t.Errorf("%s: the refusal on %s, which no run started, tells a person to free it: %q", native.Name, refused.why, r.out+r.errText)
				}
				if g.spy.ranCount(native.Name) != before {
					t.Errorf("%s ran its handler on %s", native.Name, refused.why)
				}
			}
			for _, allowed := range []struct{ why, device, session string }{
				{"its own session's device", deviceOfB, sessionB},
				{"the device its own record names", deviceOfC, sessionC},
				{"a device no session owns (d.on)", unownedDevice, sessionA},
				{"the downed device its kept run started, once it is back", deviceOfK, sessionK},
			} {
				c := codeModeCall(native.Name, allowed.device, ownArguments(t, native.Name, args, allowed.device, allowed.session), allowed.session)
				if r := g.send(t, native.Name, &c); custodyRefused(r) {
					t.Errorf("%s: a Code Mode call on %s was refused for custody: %q", native.Name, allowed.why, r.out+r.errText)
				}
			}
			for _, origin := range []wire.Origin{wire.OriginCLI, wire.OriginServe} { // no agent's call: custody is an agent rule
				c := call(native.Name, deviceOfB, args, nil)
				c.Origin, c.Session = origin, sessionA
				if r := g.send(t, native.Name, &c); custodyRefused(r) {
					t.Errorf("%s: a %s call that is no agent's was refused for custody: %q", native.Name, origin, r.out+r.errText)
				}
			}
		})
	}
	for _, name := range []string{"device appearance", "device rotate", "device posture"} { // Code Mode ops that once ran in the caller's process, unchecked
		if _, ok := g.registry.Lookup(name); !ok {
			t.Errorf("%s is not a core verb, so custody never judges it", name)
		}
	}
	t.Logf("%d verbs checked", seen)
	if seen < 30 {
		t.Fatalf("only %d verbs were checked: the registry or this test changed", seen)
	}
}

// ownArguments is args with every argument that names a device or a session pointed at the caller's own (device claim's
// session), and every one that reaches every device or a run left out, so a control call reaches only what its caller owns.
func ownArguments(t *testing.T, verb, args, device, session string) string {
	t.Helper()
	grammar := catalog().Parser(verb)
	if grammar == nil {
		t.Fatalf("no grammar for %s", verb)
	}
	own := map[string]any{}
	if err := json.Unmarshal([]byte(args), &own); err != nil {
		t.Fatal(err)
	}
	for _, a := range grammar.Arguments {
		switch a.Reach {
		case schema.ReachSession:
			own[a.Name] = session
		case schema.ReachDevice:
			if _, given := own[a.Name]; given {
				own[a.Name] = device
			}
		case schema.ReachEvery, schema.ReachRun:
			if !a.Required {
				delete(own, a.Name)
			}
		case schema.ReachNone, schema.ReachSnapshot:
		}
	}
	out, err := json.Marshal(own)
	must(t, err)
	return string(out)
}

// Every catalog argument declares a reach, and every argument that names a device, an agent session, a run or every device, pointed
// at another session's device (or given at all, for a run or every device), is refused before the handler runs, on the call's
// own device. The arguments come from the catalog's annotations, not from their names.
func TestCodeModeCustodyArguments(t *testing.T) {
	g := newGateBox(t)
	cat := catalog()
	covered := map[schema.Reach]int{}
	for name, verb := range cat.Verbs {
		if verb.Grammar == nil {
			continue
		}
		for i := range verb.Grammar.Arguments {
			a := verb.Grammar.Arguments[i]
			if !a.Reach.Valid() {
				t.Errorf("%s %s declares no valid reach (%q): verbs.json reach, from catalog_grammar.REACHES", name, a.Name, a.Reach)
				continue
			}
			if a.Reach == schema.ReachNone || a.Reach == schema.ReachSnapshot || !cat.Callable(name) || authz.InternalStep(name) {
				continue // a snapshot's custody is the state verbs'; no caller names an internal step
			}
			var value any = deviceOfB
			switch {
			case a.Reach == schema.ReachSession:
				value = sessionB
			case a.Action == "storetrue" || a.Action == "store_true":
				value = true
			case a.Reach == schema.ReachRun:
				value = "agent-20261203T000000-1-" + deviceOfB
			}
			extra, err := json.Marshal(map[string]any{a.Name: value})
			must(t, err)
			args := mergeArguments(t, minimalArguments(t, name), string(extra))
			before := g.spy.ranCount(name)
			c := codeModeCall(name, agentsession.DeviceOf(sessionA), args, sessionA)
			r := g.send(t, name, &c)
			if !custodyRefused(r) {
				t.Errorf("%s %s=%v (reach %s) from session %s's own device was not refused: exit %+v out %q", name, a.Name, value, a.Reach,
					sessionA, r.exit, r.out+r.errText)
			}
			if g.spy.ranCount(name) != before {
				t.Errorf("%s %s ran its handler on a call the custody check refuses", name, a.Name)
			}
			covered[a.Reach]++
			if a.Reach == schema.ReachEvery || value == true {
				continue
			}
			for _, odd := range []any{[]any{value}, 7, map[string]any{"name": value}} { // fail closed: a name that is no string (REVIEW-2006b H3)
				extra, err := json.Marshal(map[string]any{a.Name: odd})
				must(t, err)
				c := codeModeCall(name, agentsession.DeviceOf(sessionA), mergeArguments(t, minimalArguments(t, name), string(extra)), sessionA)
				if r := g.send(t, name, &c); !strings.Contains(r.out+r.errText, "a value that is not a name") && !custodyRefused(r) {
					t.Errorf("%s %s=%v (reach %s, not a string) was not refused: exit %+v out %q", name, a.Name, odd, a.Reach, r.exit, r.out+r.errText)
				}
			}
		}
	}
	t.Logf("refused by reach: %v", covered)
	for _, reach := range []schema.Reach{schema.ReachDevice, schema.ReachSession, schema.ReachRun, schema.ReachEvery} {
		if covered[reach] == 0 {
			t.Errorf("no callable argument of reach %s was checked: the catalog or this test changed", reach)
		}
	}
}

// A Code Mode step's own store call (a Python step reading its device's session record: `device appearance`, `device rotate`)
// is its agent session's when the call says so, as the front's and frostline_corecall's calls do: the session's own a-ID device is
// then reached, and the same call that names no session is refused for custody (the seal audit's bug 1, where it failed
// `internal` from MCP execute).
func TestAStepsStoreCallOfItsOwnDeviceIsItsSessions(t *testing.T) {
	g := newGateBox(t)
	for _, tc := range []struct {
		session string
		refused bool
	}{{sessionB, false}, {"", true}, {sessionA, true}} {
		c := codeModeCall("_session", "", `{"action":"get","device":"`+deviceOfB+`"}`, tc.session)
		if r := g.send(t, "_session", &c); custodyRefused(r) != tc.refused {
			t.Errorf("session %q: the store read of %s refused for custody = %v, want %v: %q", tc.session, deviceOfB, custodyRefused(r), tc.refused, r.out+r.errText)
		}
	}
}
