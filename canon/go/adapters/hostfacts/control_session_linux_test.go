package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
)

func TestReadControlSessionReadsTheStore(t *testing.T) {
	state := t.TempDir()
	const device model.DeviceID = "named"
	record := []byte(`{"id":"named","state":"ready","boot_id":"test-boot","t_up":10.25,"supervisor_pid":123}`)
	uid := uint32(os.Geteuid()) //nolint:gosec // Linux effective uid is a uint32
	store := book{sessions: map[string][]byte{"named": record}}
	session, err := ReadControlSession(t.Context(), state, uid, device, store)
	if err != nil {
		t.Fatal(err)
	}
	if session.Endpoint.Root != state || session.Endpoint.PID != 123 {
		t.Fatalf("unexpected control endpoint: %+v", session.Endpoint)
	}
	// A session.json in the state tree is never read: the store is the only authority.
	dir := filepath.Join(state, "frostline-agent", "devices", "other")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "session.json"), record, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadControlSession(t.Context(), state, uid, "other", store); !errors.Is(err, ErrNoControlSession) {
		t.Fatalf("a session file was read: %v", err)
	}
	// The session started without --device is read under the solo key whether the caller names it "" or "solo", as status
	// reads it; a record stored under the literal key "solo" is not that session.
	solo := book{sessions: map[string][]byte{SoloSessionKey: record, "solo": []byte(`{"id":"literal","state":"ready"}`)}}
	for _, name := range []model.DeviceID{"", "solo"} {
		if session, err := ReadControlSession(t.Context(), state, uid, name, solo); err != nil || session.ID != "named" {
			t.Fatalf("solo session as %q: %+v %v", name, session, err)
		}
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, nil); !errors.Is(err, ErrNoSessionBook) {
		t.Fatalf("no store: %v", err)
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, book{fail: map[string]bool{"session:named": true}}); !errors.Is(err, errBook) {
		t.Fatalf("store error: %v", err)
	}
}

// The session's owner is its run's owner in the store; an "owner" in the record (device-readable state) is ignored.
func TestControlSessionOwnerComesFromTheStore(t *testing.T) {
	state := t.TempDir()
	const device model.DeviceID = "named"
	run := filepath.Join(state, "runs", "r1")
	record := []byte(`{"id":"r1","state":"ready","boot_id":"b","t_up":10.25,"supervisor_pid":123,"owner":"mallory","run":"` + run + `"}`)
	uid := uint32(os.Geteuid()) //nolint:gosec // Linux effective uid is a uint32
	sessions := map[string][]byte{"named": record}
	for _, c := range []struct {
		owners book
		want   model.Owner
	}{{book{sessions: sessions, owners: map[string]string{"run:r1": "alice"}}, "alice"}, {book{sessions: sessions}, ""}} {
		session, err := ReadControlSession(t.Context(), state, uid, device, c.owners)
		if err != nil || session.Owner != c.want {
			t.Fatalf("owner %q (%v), want %q", session.Owner, err, c.want)
		}
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, book{sessions: sessions, fail: map[string]bool{"run:r1": true}}); !errors.Is(err, errBook) {
		t.Fatalf("store error: %v", err)
	}
}

// What the control server is told of the record: the members it goes by, as they are stored now, and nothing of another session.
func TestSessionFactsAreTheStoresOwnWordNow(t *testing.T) {
	store := book{sessions: map[string][]byte{"named": []byte(
		`{"id":"r1","state":"ready","boot_id":"b","t_up":10.25,"generation":3,"context":77,"run":"/state/runs/r1","supervisor_pid":123,"app":{"dir":"/x"}}`)}}
	facts := SessionFacts(store, "named", "r1")
	if got := string(facts(t.Context())); got != `{"id":"r1","state":"ready","run":"/state/runs/r1","t_up":10.25,"generation":3,"context":77}` {
		t.Fatal(got)
	}
	store.sessions["named"] = []byte(`{"id":"r1","state":"relaunching","t_up":10.25}`)
	if got := string(facts(t.Context())); got != `{"id":"r1","state":"relaunching","t_up":10.25}` {
		t.Fatal(got)
	}
	store.sessions["named"] = []byte(`{"id":"r2","state":"ready","t_up":11}`) // a swap put another session there
	if got := facts(t.Context()); got != nil {
		t.Fatalf("another session's record was told: %s", got)
	}
	delete(store.sessions, "named")
	if got := facts(t.Context()); got != nil {
		t.Fatalf("no record, and yet: %s", got)
	}
}
