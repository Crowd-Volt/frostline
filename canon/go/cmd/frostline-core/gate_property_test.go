package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"strings"
	"sync"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// The gate properties are stated over the registry the core really builds (coreNatives), served on a team box with the real
// catalog manifest and decoders, so a verb that registers without its read gate, or a gate declared for a verb that does
// not apply it, fails here and not on a member's device. They read the registry: no verb is named in this file.

// gateBox is a team box (the test's own account is member B; alice is member A and owns device "alice") that serves every verb
// coreNatives registers, each handler wrapped in a spy that notes it ran.
type gateBox struct {
	*box
	spy      *handlerSpy
	registry *service.Natives
	// foreign is a device B owns whose live session is a run alice started.
	foreign string
	// own is a device B owns with no session.
	own string
	// facts are the box's host facts, for the verdicts the test asks authz for.
	facts hostfacts.Host
	// account is B.
	account string
}

type handlerSpy struct {
	ran map[string]int
	mu  sync.Mutex
}

func (s *handlerSpy) ranCount(verb string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.ran[verb]
}

// newGateBox builds the box. B is the account the test runs as: the socket's peer credentials make the call B's.
func newGateBox(t *testing.T) *gateBox {
	t.Helper()
	_, _, name := me(t)
	spy := &handlerSpy{ran: map[string]int{}}
	var registry *service.Natives
	var facts hostfacts.Host
	b := newBoxPark(t, true, 0, nil, nil, nil, nil, func(cfg *service.Config) {
		bridge, ok := cfg.Legacy.(*legacyBridge)
		host, factsOK := cfg.Facts.(hostfacts.Host)
		if !ok || !factsOK {
			t.Fatalf("the test box's legacy runner is %T and its facts %T", cfg.Legacy, cfg.Facts)
		}
		facts = host
		store, storeOK := bridge.owners.(*sqlite.Store)
		if !storeOK {
			t.Fatalf("the test box's ownership book is %T", bridge.owners)
		}
		cat := catalog()
		families, closeNatives, err := coreFamilies(t.Context(), bridge, store, cat, facts,
			func(string) (uint32, error) { return 0, errors.New("not a member") }, nil, newBlobStore(facts.State, &bridge.archives),
			t.TempDir(), facts.State, 0, "owner")
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = closeNatives() })
		for _, family := range families {
			for i := range family.Verbs {
				verb, handle := family.Verbs[i].Name, family.Verbs[i].Handle
				family.Verbs[i].Handle = func(ctx context.Context, c *service.Request) (service.Reply, error) {
					spy.mu.Lock()
					spy.ran[verb]++
					spy.mu.Unlock()
					return handle(ctx, c)
				}
			}
		}
		var err2 error
		registry, err2 = service.NewFamilies(families...)
		if err2 != nil {
			t.Fatal(err2)
		}
		verbs, err := service.ManifestFromSchema(cat)
		if err != nil {
			t.Fatal(err)
		}
		decoders := service.SchemaDecoders(cat)
		maps.Copy(decoders, service.NativeDecoders(cat))
		cfg.Natives, cfg.Verbs, cfg.Decoders = registry, verbs, decoders
	})
	base := authz.DefaultDevice(name, facts)
	g := &gateBox{box: b, spy: spy, registry: registry, own: base + "-2", foreign: base, facts: facts, account: name}
	for _, device := range []string{g.own, g.foreign} {
		if err := b.owners.SetOwner(t.Context(), sqlite.OwnerDevice, device, name); err != nil {
			t.Fatal(err)
		}
	}
	// B's default device has a live session alice started: a Code Mode run of B's reaches only runs B owns.
	run := "run-foreign"
	seedSession(t, b.owners, g.foreign, []byte(fmt.Sprintf(`{"id":%q,"state":"ready","device":%q,"run":%q}`, run, g.foreign, b.state+"/runs/"+run)))
	if err := b.owners.SetOwner(t.Context(), sqlite.OwnerRun, run, "alice"); err != nil {
		t.Fatal(err)
	}
	// B's other device has a live session B started: the control, which the gate must let through.
	own := "run-own"
	seedSession(t, b.owners, g.own, []byte(fmt.Sprintf(`{"id":%q,"state":"ready","device":%q,"run":%q}`, own, g.own, b.state+"/runs/"+own)))
	if err := b.owners.SetOwner(t.Context(), sqlite.OwnerRun, own, name); err != nil {
		t.Fatal(err)
	}
	return g
}

// send sends a call, handing over the descriptor of every required input file its grammar names (a gesture file, a source file):
// without it the call is refused as a usage error before it reaches any gate.
func (g *gateBox) send(t *testing.T, verb string, c *wire.Call) reply {
	t.Helper()
	w := dial(t, g.sock)
	var files []*os.File
	args := map[string]any{}
	if err := json.Unmarshal(c.Args, &args); err != nil {
		t.Fatal(err)
	}
	grammar := catalog().Parser(verb)
	if grammar == nil {
		t.Fatalf("no grammar for %s", verb)
	}
	for _, a := range grammar.Arguments {
		if a.Required && a.IOKind == schema.InFile {
			input, err := os.CreateTemp(t.TempDir(), "input-*.json")
			must(t, err)
			_, err = input.WriteString(`[[[0,10,10],[300,20,20]]]`)
			must(t, err)
			ro, err := os.Open(input.Name()) //nolint:gosec // a fixture of this test
			must(t, err)
			files = append(files, ro)
			args[a.Name] = "/caller/" + a.Name
			c.FDs = append(c.FDs, wire.FDSpec{Name: wire.SlotName(a.Name), Kind: wire.FDInFile})
		}
	}
	raw, err := json.Marshal(args)
	must(t, err)
	c.Args = raw
	must(t, w.Send(*c, files...))
	for _, f := range files {
		_ = f.Close()
	}
	return collect(t, w)
}

// minimalOverrides are the verbs whose smallest call is a sub-form the grammar does not mark required.
var minimalOverrides = map[string]string{"snapshot": `{"action":"list"}`}

// minimalArguments is the smallest argument document the catalog's grammar accepts for a verb: every required argument gets a
// value of its kind. A verb whose required argument needs a descriptor or a value this cannot guess is a reason to extend this
// function, not to skip the verb.
func minimalArguments(t *testing.T, verb string) json.RawMessage {
	t.Helper()
	if given, ok := minimalOverrides[verb]; ok {
		return json.RawMessage(given)
	}
	grammar := catalog().Parser(verb)
	if grammar == nil {
		t.Fatalf("no grammar for %s", verb)
	}
	args := map[string]any{}
	for _, a := range grammar.Arguments {
		if !a.Required && len(a.Flags) > 0 {
			continue
		}
		if a.Action == "help" || a.Nargs.Pattern == "?" || a.Nargs.Pattern == "*" {
			continue
		}
		var value any = "x"
		switch {
		case len(a.Choices) > 0:
			if err := json.Unmarshal(a.Choices[0], &value); err != nil {
				t.Fatal(err)
			}
		case a.Type == "int":
			value = 1
		case a.Type == "float":
			value = 1.0
		case a.Action == "storetrue" || a.Action == "store_true":
			value = true
		}
		args[a.Name] = value
	}
	raw, err := json.Marshal(args)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

// lateReads are the registered verbs the pipeline lets reach their handler on a deferral, because the handler applies the
// read gate itself against the host's records, and that read a named device (authz.DeviceReads). The late reads that resolve
// against the caller's own runs and devices instead (devices, ps, wait, doctor, report, autopsy: authz.ResolvedReads) and the
// ones that name no device (apps, version) have no foreign device to refuse; their tests are the verbs' own.
func lateReads(t *testing.T, registry *service.Natives) []service.Native {
	t.Helper()
	manifest, err := service.ManifestFromSchema(catalog())
	if err != nil {
		t.Fatal(err)
	}
	var out []service.Native
	for _, native := range registry.Verbs() {
		row, ok := manifest.Lookup(native.Name)
		if native.Gate == service.LateRead && ok && row.Guard.DeviceGate == "owner" && authz.DeviceReads(native.Name) {
			out = append(out, native)
		}
	}
	return out
}

// ungatedLateReads are late reads whose Go handler applies no read gate: the host step the handler asks for refuses a foreign
// device as before. The pipeline's read-gate stage (E0a r2: every Gate == LateRead verb) removes the entry, and this test fails
// when an entry is no longer needed, so the list can only shrink.
var ungatedLateReads = map[string]string{
	"snapshot": "E0a r2 read-gate stage: the Go handler never gates, the Python host step does",
}

func denied(r reply) bool {
	if r.exit == nil || r.exit.Code != 2 {
		return false
	}
	return strings.Contains(r.out+r.errText, `"error": "permission"`) || strings.Contains(r.out+r.errText, `"error":"permission"`)
}

// Every late read that names a device refuses member B on member A's device, from the CLI and from a Code Mode run, and
// refuses a Code Mode run of B's on B's own device when the run on it is a foreign run. The control is B's own device: the
// same call is not refused for a permission reason, so the refusal above is the gate and not the verb refusing everything.
func TestEveryLateReadRefusesAnotherMembersDeviceAndAForeignRun(t *testing.T) {
	g := newGateBox(t)
	reads := lateReads(t, g.registry)
	covered := map[string]bool{}
	for _, native := range reads {
		covered[native.Name] = true
	}
	// Every other late read resolves against the caller's own runs and devices (authz.ResolvedReads) or names no device (the
	// manifest exempts it): they have no foreign device to refuse. A late read that is neither is not covered: it fails here.
	manifest, err := service.ManifestFromSchema(catalog())
	if err != nil {
		t.Fatal(err)
	}
	for _, native := range g.registry.Verbs() {
		row, _ := manifest.Lookup(native.Name)
		if native.Gate == service.LateRead && !covered[native.Name] && !authz.ResolvedReads(native.Name) && row.Guard.DeviceGate != "exempt" {
			t.Errorf("%s is a late read the gate property does not cover: it is no device read, no resolved read and not exempt", native.Name)
		}
	}
	if len(reads) < 12 {
		t.Fatalf("only %d late reads name a device: the registry or the property changed", len(reads))
	}
	for _, native := range reads {
		t.Run(native.Name, func(t *testing.T) {
			args := minimalArguments(t, native.Name)
			debt, listed := ungatedLateReads[native.Name]
			cli := call(native.Name, "alice", string(args), nil)
			codeMode := call(native.Name, "alice", string(args), nil)
			codeMode.Origin = wire.OriginCodeMode
			foreign := call(native.Name, g.foreign, string(args), nil)
			foreign.Origin = wire.OriginCodeMode
			refused := true
			for what, c := range map[string]wire.Call{"as member B on member A's device": cli,
				"in a Code Mode run on member A's device": codeMode, "in a Code Mode run on a foreign run of B's device": foreign} {
				if r := roundTrip(t, g.sock, c); !denied(r) {
					refused = false
					if !listed {
						t.Errorf("%s %s was not refused: exit %+v out %q err %q", native.Name, what, r.exit, r.out, r.errText)
					}
				}
			}
			if listed && refused {
				t.Errorf("%s is refused everywhere now: remove its ungatedLateReads entry (%s)", native.Name, debt)
			}
			own := call(native.Name, g.own, string(args), nil)
			if r := roundTrip(t, g.sock, own); denied(r) {
				t.Errorf("%s refused member B on B's own device, which has B's live run: %q", native.Name, r.out+r.errText)
			}
		})
	}
}

// No verb that takes a positive grant runs its handler on a deferral: a member naming a device nobody has started is the case
// authz cannot decide from host facts, and only the late-read and late-write gates may let that call through. The handler
// may run when authz itself allows the call (the sub-forms that name no device's data, `data list`).
func TestNoGrantRequiredVerbRunsOnADeferral(t *testing.T) {
	g := newGateBox(t)
	manifest, err := service.ManifestFromSchema(catalog())
	if err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, native := range g.registry.Verbs() {
		row, ok := manifest.Lookup(native.Name)
		if native.Gate != service.GrantRequired || !ok || row.Guard.DeviceGate != "owner" {
			continue
		}
		checked++
		t.Run(native.Name, func(t *testing.T) {
			args := minimalArguments(t, native.Name)
			var sub struct{ Action string }
			_ = json.Unmarshal(args, &sub)
			// The device is free: not B's, nobody's, and not a name B may start as theirs. authz defers or refuses it.
			const device = "free1"
			verdict := authz.Decide(authz.Caller{Account: g.account, Team: true},
				&authz.Request{Verb: native.Name, Sub: sub.Action, Device: device, Read: authz.IsRead(native.Name)}, g.facts)
			before := g.spy.ranCount(native.Name)
			c := call(native.Name, device, string(args), nil)
			r := g.send(t, native.Name, &c)
			if strings.Contains(r.out+r.errText, `"error":"usage"`) || strings.Contains(r.out+r.errText, `"error": "usage"`) {
				t.Fatalf("%s: the minimal arguments are refused as usage, so the call never reached the gate: %q", native.Name, r.out+r.errText)
			}
			ran := g.spy.ranCount(native.Name) != before
			if allowed, isAllowed := verdict.(authz.Allowed); ran && (!isAllowed || !allowed.Valid()) {
				t.Errorf("%s ran its handler on a call authz answered %T", native.Name, verdict)
			}
		})
	}
	if checked < 5 {
		t.Fatalf("only %d grant-only verbs name a device: the registry or the property changed", checked)
	}
}
