package main

import (
	"fmt"
	"maps"
	"os"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
	agentsession "frostline/session"
)

const (
	sessionN    = "sessn" // an agent session whose connection names the session started without --device (frostline mcp --device solo)
	soloRefusal = "the device started without --device (solo) is the person's"
)

// soloArgs are the arguments of the device verbs these tests send on the session started without --device.
var soloArgs = map[string]string{"look": `{}`, "tap": `{"x":10,"y":20}`, "type": `{"text":"hi"}`, "down": `{}`,
	"wait": `{"label":"Hello","contains":true,"timeout":0}`, "up": `{"target":"Hello"}`}

// soloBox is a gate box (the real catalog and custody) whose session started without --device is up and ready.
func soloBox(t *testing.T) *gateBox {
	t.Helper()
	g := newGateBox(t)
	agentBook(t, g)
	seedSession(t, g.owners, sqlite.SoloSession,
		[]byte(fmt.Sprintf(`{"id":"run-solo","boot_id":"b","state":"ready","t_up":5.0,"supervisor_pid":%d}`, os.Getpid())))
	return g
}

// soloSend sends verb with args on device as a call of session, an agent's (RunOwnerOnly) or a person's, and says whether
// custody refused it with the solo words and whether its handler ran.
func soloSend(t *testing.T, g *gateBox, verb, args, device, session string, agent bool) (refused, ran bool, text string) {
	t.Helper()
	r, ran := soloReply(t, g, verb, args, device, session, agent)
	text = r.out + r.errText
	return custodyRefused(r) && strings.Contains(text, soloRefusal), ran, text
}

// soloReply is soloSend's reply as it came, and whether the handler ran.
func soloReply(t *testing.T, g *gateBox, verb, args, device, session string, agent bool) (reply, bool) {
	t.Helper()
	before := g.spy.ranCount(verb)
	c := call(verb, device, args, nil)
	c.Session = session
	if agent {
		c = agentCall(verb, device, args, session, wire.OriginCodeMode)
	}
	r := g.send(t, verb, &c)
	return r, g.spy.ranCount(verb) != before
}

// root ruling 12-10 on SEC-2584 H1: the check of the session started without --device is default-deny. Every verb the core
// serves, a new one too (the catalog's callable verbs, as the manifest takes them), sent naming no device or "solo" by an agent
// session that does not name solo, is refused before its handler runs, unless service.DeviceFree lists it as never touching a
// device; a listed verb is never refused with the solo words. A verb another gate refuses first (one that names a run, a
// forward change) is refused all the same: what counts is that the call is never accepted and its handler never runs.
func TestEveryVerbOnTheSoloSessionIsRefusedToAnAgentThatDoesNotNameIt(t *testing.T) {
	g := soloBox(t)
	cat := catalog()
	natives := map[string]bool{}
	for _, native := range g.registry.Verbs() {
		natives[native.Name] = true
	}
	var free []string
	checked := 0
	for name := range cat.Verbs {
		if !cat.Callable(name) || authz.InternalStep(name) || cat.Parser(name) == nil {
			continue // a group word (token, help) has no call of its own: its sub-verbs are listed
		}
		checked++
		if service.DeviceFree(name) {
			free = append(free, name)
		}
		args := string(minimalArguments(t, name))
		for _, device := range []string{"", ports.SoloDevice} {
			r, ran := soloReply(t, g, name, args, device, sessionA, true)
			text := r.out + r.errText
			switch {
			case service.DeviceFree(name) && strings.Contains(text, soloRefusal):
				t.Errorf("%s by %q: a verb that never touches a device was refused for the solo session: %s", name, device, text)
			case !service.DeviceFree(name) && (r.accepted || ran):
				t.Errorf("%s by %q: an agent session that does not name solo reached it: accepted %v ran %v: %s", name, device, r.accepted, ran, text)
			}
		}
	}
	// The table is pinned: adding a verb to it (status, logs) is a reviewed change to this test, and each verb in it is one the
	// core decodes, so none stands for a legacy verb the core does not serve yet.
	if got, want := strings.Join(service.DeviceFreeVerbs(), ","), deviceFreeWant; got != want {
		t.Errorf("service.DeviceFree lists %s, want exactly %s", got, want)
	}
	decoders := service.SchemaDecoders(cat)
	maps.Copy(decoders, service.NativeDecoders(cat))
	for _, name := range service.DeviceFreeVerbs() {
		if decoders[name] == nil {
			t.Errorf("service.DeviceFree lists %s, which the core does not decode", name)
		}
	}
	if !natives["wait"] || service.DeviceFree("wait") {
		t.Error("wait reads the device's screen: it must be a served verb the solo check covers (SEC-2584 H1)")
	}
	t.Logf("%d verbs checked, %d device-free: %v", checked, len(free), free)
	if checked < 40 {
		t.Fatalf("only %d verbs were checked: the catalog or this test changed", checked)
	}
}

// An argument that names the session started without --device ("", "solo" or its store key) is checked as the call's device is.
// deviceFreeWant is service.DeviceFree's verbs, sorted: the verbs that never touch a device.
const deviceFreeWant = "_blob,_enroll,app add,app list,app remove,device claim,device list,device types,version"

func TestAnArgumentNamingTheSoloSessionIsChecked(t *testing.T) {
	g := soloBox(t)
	for _, device := range []string{"", ports.SoloDevice, sqlite.SoloSession} {
		args := fmt.Sprintf(`{"action":"get","device":%q}`, device)
		if refused, ran, text := soloSend(t, g, "_session", args, "plain-b", sessionA, true); !refused || ran {
			t.Errorf("_session naming %q reached the solo session's record: refused %v ran %v: %s", device, refused, ran, text)
		}
	}
	// Only _session's get, put and merge name a device by that argument: its other actions use it for a run, a count or a cursor,
	// and keep the check of the call's device, here the session started without --device.
	for _, args := range []string{`{"action":"run-recent","device":"5"}`, `{"action":"run-get","device":"run-solo"}`,
		`{"action":"boot-get","device":"run-solo"}`, `{"action":"list","device":"cursor1"}`, `{"action":"live"}`, `{"action":"app-list","device":"a-sessa"}`} {
		if refused, ran, text := soloSend(t, g, "_session", args, "", sessionA, true); !refused || ran {
			t.Errorf("_session %s naming no device reached the solo session: refused %v ran %v: %s", args, refused, ran, text)
		}
	}
	// Only a verb that names the device it touches by an argument (_session) is judged by that argument alone: fork's NAME is the
	// new device, and the device it copies is the call's own, here the session started without --device.
	if refused, ran, text := soloSend(t, g, "fork", `{"name":"newdev"}`, "", sessionA, true); !refused || ran {
		t.Errorf("a fork naming no device reached the solo session: refused %v ran %v: %s", refused, ran, text)
	}
}

// Root ruling 12-10 on SEC-2584 L2, M2: an agent session reaches the session started without --device only while it names it
// (frostline mcp --device solo), for every verb, its `up` too: an agent never starts it. A person's call is unchanged, and so is
// a call of no agent session (the person's own `frostline run` from a shell) while no agent session names it. An agent's call
// on a named device no agent session owns is unchanged.
func TestOnlyAnAgentSessionThatNamesSoloReachesIt(t *testing.T) {
	g := soloBox(t)
	verbs := []string{"look", "tap", "type", "wait", "up", "down"}
	for _, verb := range verbs {
		for _, device := range []string{"", ports.SoloDevice} {
			if verb == "up" && device == ports.SoloDevice {
				continue // up keeps the name, which the device name check refuses as reserved, for everyone
			}
			if refused, _, text := soloSend(t, g, verb, soloArgs[verb], device, sessionA, true); !refused {
				t.Errorf("%s by %q: an agent session that does not name solo reached it: %s", verb, device, text)
			}
			if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], device, "", true); refused || !ran {
				t.Errorf("%s by %q: a call of no agent session was refused while no session names solo: ran %v: %s", verb, device, ran, text)
			}
			if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], device, "", false); refused || !ran {
				t.Errorf("%s by %q: a person's call was refused: ran %v: %s", verb, device, ran, text)
			}
		}
		if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], unownedDevice, sessionA, true); refused || !ran {
			t.Errorf("%s: an agent's call on a named device no agent session owns was refused: ran %v: %s", verb, ran, text)
		}
	}
	if _, err := g.agents.Start(sessionN, agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true, Named: ports.SoloDevice}); err != nil {
		t.Fatal(err)
	}
	for _, verb := range verbs {
		for _, device := range []string{"", ports.SoloDevice} {
			if verb == "up" && device == ports.SoloDevice {
				continue
			}
			if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], device, sessionN, true); refused || !ran {
				t.Errorf("%s by %q: the agent session that names solo was refused: ran %v: %s", verb, device, ran, text)
			}
			if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], device, sessionA, true); !refused || ran {
				t.Errorf("%s by %q: another agent session reached the session N names: %s", verb, device, text)
			}
			if refused, ran, text := soloSend(t, g, verb, soloArgs[verb], device, "", true); !refused || ran {
				t.Errorf("%s by %q: a call of no agent session reached solo while agent session N names it: %s", verb, device, text)
			}
		}
	}
}
