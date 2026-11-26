package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
)

// runBook is an in-memory ownership store keyed by run ID.
type runBook map[string]string

func (b runBook) RunOwner(_ context.Context, run string) (string, bool, error) {
	owner, found := b[run]
	return owner, found, nil
}

func (b runBook) DeviceOwner(context.Context, string) (string, bool, error) { return "", false, nil }

func writeGateSession(t *testing.T, state, device, id string, mode os.FileMode) {
	t.Helper()
	dir := filepath.Join(state, "frostline-agent", "devices", device)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(map[string]any{"id": id, "run": filepath.Join(state, "runs", id), "device": device,
		"state": "ready", "supervisor_pid": 5})
	if err != nil {
		t.Fatal(err)
	}
	name := filepath.Join(dir, "session.json")
	if err := os.WriteFile(name, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(name, mode); err != nil {
		t.Fatal(err)
	}
}

// Canary 4.38.1 check 5: on a team box the read gate's own Host carried no ownership store, so every session read failed
// and each `frostline look` ended rc 20. The gate must read the run's owner from the store serve() wires into the facts.
func TestTheReadGateReadsTheRunOwnerFromTheOwnershipStore(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	writeGateSession(t, state, "mine", "run-a", 0o600)
	deps := newStatusDeps(t.TempDir(), state, hostfacts.Host{State: state, Owners: runBook{"run-a": "alice"}})
	got, err := deps.session(t.Context(), "mine", "alice")
	if err != nil || got.Owner != "alice" {
		t.Fatalf("session %+v, %v", got, err)
	}
}

// A refusal of the gate's own must reach the caller: the rc 20 above printed nothing at all.
func TestLookSaysWhyWhenTheReadGateCannotReadTheSession(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	writeGateSession(t, state, "alice", "run-a", 0o606) // world-writable: not a record the gate trusts
	facts := hostfacts.Host{State: state, Owners: runBook{"run-a": "alice"}}
	handlers := lateReadHandlers(t.TempDir(), state, facts, &legacyBridge{owners: facts.Owners})
	for _, verb := range []string{"look", "screenshot"} {
		c := statusCall(t, "alice", true, "alice")
		var out, errOut statusOut
		c.Stdout, c.Stderr = &out, &errOut
		o := handlers[verb](t.Context(), c)
		if o.Code != 20 || !strings.Contains(out.String(), `"error":"device-failed"`) ||
			!strings.Contains(out.String(), "session record could not be read") {
			t.Fatalf("%s: outcome %+v stdout %q stderr %q", verb, o, out.String(), errOut.String())
		}
	}
}
