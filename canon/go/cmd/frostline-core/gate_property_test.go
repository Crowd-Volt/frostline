package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"sync"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/private"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// gateBox is a box that serves every verb coreFamilies registers, with the real catalog manifest and decoders, each handler wrapped
// in a spy that notes it ran. The properties stated over it read the registry: no verb is named here.
type gateBox struct {
	*box
	spy      *handlerSpy
	registry *service.Natives
	// agents is the box's agent session book (service.Config.AgentSessions), empty until a test starts a session in it.
	agents *agentsession.Store
	// own is a device with a live session.
	own string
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

// newGateBox builds the box, with the config edits a test adds. B is the account the test runs as: the socket's peer credentials make the call B's.
func newGateBox(t *testing.T, with ...func(*service.Config)) *gateBox {
	t.Helper()
	spy := &handlerSpy{ran: map[string]int{}}
	var registry *service.Natives
	agentState := t.TempDir()
	agents, err := agentsession.Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return agentState
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	b := newBoxPark(t, 0, nil, nil, nil, nil, func(cfg *service.Config, state string) {
		cfg.AgentSessions, cfg.Sessions, cfg.Private = agents, gateRuns{}, private.Open(state)
		bridge, ok := cfg.Legacy.(*legacyBridge)
		if !ok {
			t.Fatalf("the test box's legacy runner is %T", cfg.Legacy)
		}
		store, storeOK := bridge.owners.(*sqlite.Store)
		if !storeOK {
			t.Fatalf("the test box's ownership book is %T", bridge.owners)
		}
		cat := catalog()
		families, closeNatives, err := coreFamilies(t.Context(), bridge, store, cat,
			func(string) (uint32, error) { return 0, errors.New("not a member") }, nil, newBlobStore(state, &bridge.archives),
			t.TempDir(), state, uint32(os.Getuid()), "owner") //nolint:gosec // a uid is none below 0; the folders are this account's, as the core's are: a read of a run's record goes the whole way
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
		for _, edit := range with {
			edit(cfg)
		}
	})
	g := &gateBox{box: b, spy: spy, registry: registry, own: "own-1", agents: agents}
	run := "run-own"
	seedSession(t, b.owners, g.own, []byte(fmt.Sprintf(`{"id":%q,"state":"ready","device":%q,"run":%q}`, run, g.own, b.state+"/runs/"+run)))
	return g
}

// send sends a call, handing over the descriptor of every required input file its grammar names (a gesture file, a source file):
// without it the call is refused as a usage error before it reaches any gate.
func (g *gateBox) send(t *testing.T, verb string, c *wire.Call) reply {
	t.Helper()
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
	w := dial(t, g.sock) // after the fixtures: the core gives a connection CallReadLimit (5 s) to send its call frame
	must(t, w.Send(*c, files...))
	_ = w.Send(wire.StdinEOF{}) // as the front ends a call's input: a command that reads it does not wait for more
	for _, f := range files {
		_ = f.Close()
	}
	return collect(t, w)
}

// minimalOverrides are the verbs whose smallest call is a sub-form the grammar does not mark required: record with no flag
// is a take.
var minimalOverrides = map[string]string{"record": `{"out":"/caller/take"}`, "expect": `{"visible":["Done"]}`,
	"device appearance": `{"style":"dark"}`, "device rotate": `{"orientation":"portrait"}`, "device posture": `{"state":"half"}`}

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
