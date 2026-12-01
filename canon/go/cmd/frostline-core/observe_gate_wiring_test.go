package main

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
)

func gateSession(t *testing.T, state, device, id string) *sqlite.Store {
	t.Helper()
	raw, err := json.Marshal(map[string]any{"id": id, "run": filepath.Join(state, "runs", id), "device": device,
		"state": "ready", "supervisor_pid": 5})
	if err != nil {
		t.Fatal(err)
	}
	store := testOwners(t)
	seedSession(t, store, device, raw)
	must(t, store.SetOwner(t.Context(), sqlite.OwnerRun, id, "alice"))
	return store
}

// Canary 4.38.1 check 5: on a team box the read gate's own Host carried no ownership store, so every session read failed
// and each `frostline look` ended rc 20. The gate must read the run's owner from the store serve() wires into the facts.
func TestTheReadGateReadsTheRunOwnerFromTheOwnershipStore(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	book := gateSession(t, state, "mine", "run-a")
	deps := newStatusDeps(t.TempDir(), state, hostfacts.Host{State: state, Owners: book}, book)
	got, err := deps.session(t.Context(), "mine", "alice")
	if err != nil || got.Owner != "alice" {
		t.Fatalf("session %+v, %v", got, err)
	}
}

// A refusal of the gate's own must reach the caller: the rc 20 above printed nothing at all.
func TestLookSaysWhyWhenTheReadGateCannotReadTheSession(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	book := gateSession(t, state, "alice", "run-a")
	seedSession(t, book, "alice", []byte(`{"id":"run-a","id":"run-b"}`)) // a duplicate key: not a record the gate trusts
	facts := hostfacts.Host{State: state, Owners: book}
	handlers := lateReadHandlers(t.TempDir(), state, facts, &legacyBridge{owners: book})
	deps := newStatusDeps(t.TempDir(), state, facts, book)
	for _, verb := range []string{"look", "screenshot"} {
		c := statusCall(t, "alice", true, "alice")
		var out, errOut statusOut
		c.Stdout, c.Stderr = &out, &errOut
		c.Verb = wire.VerbName(verb)
		o, _ := readGated(deps, verb, handlers[verb])(t.Context(), c)
		if o.Code != 20 || !strings.Contains(out.String(), `"error":"device-failed"`) ||
			!strings.Contains(out.String(), "session record could not be read") {
			t.Fatalf("%s: outcome %+v stdout %q stderr %q", verb, o, out.String(), errOut.String())
		}
	}
}
