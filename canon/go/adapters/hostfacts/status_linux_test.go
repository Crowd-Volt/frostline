package hostfacts

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestStatusSessionBindsInstalledRunOwner(t *testing.T) {
	const id = "agent-test-canary-core"
	owners := book{owners: map[string]string{"run:" + id: "alice"}, sessions: map[string][]byte{}}
	h := &StatusReads{State: filepath.Join(t.TempDir(), "var", "lib", "frostline"), Owners: owners, Sessions: owners}
	run := filepath.Join(h.State, "runs", id)
	write := func(key string, value any) {
		t.Helper()
		body, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		owners.sessions[key] = body
	}
	session := map[string]any{"id": id, "run": run, "device": "canary-core", "state": "ready", "owner": "bob", "supervisor_pid": 5}
	write("canary-core", session)
	read := func() (StatusSession, error) {
		return h.ReadStatusSession(t.Context(), "canary-core", "alice")
	}
	got, err := read()
	if err != nil || got.Owner != "alice" || got.ID != id {
		t.Fatalf("read returned %+v, %v", got, err)
	}

	if denied, rerr := h.ReadStatusSession(t.Context(), "canary-core", "bob"); !errors.Is(rerr, ErrStatusOwner) || !reflect.DeepEqual(denied, StatusSession{}) {
		t.Fatalf("different member received %+v, %v", denied, rerr)
	}
	delete(owners.owners, "run:"+id)
	if denied, rerr := read(); !errors.Is(rerr, ErrStatusOwner) || !reflect.DeepEqual(denied, StatusSession{}) {
		t.Fatalf("missing owner returned %+v, %v", denied, rerr)
	}
	owners.owners["run:"+id] = "alice"

	session["run"] = filepath.Join(h.State, "runs", "different-run")
	write("canary-core", session)
	if got, err = read(); !errors.Is(err, errStatusSession) {
		t.Fatalf("accepted mismatched run: %+v, %v", got, err)
	}
	session["run"] = run
	session["device"] = "different-device"
	write("canary-core", session)
	if got, err = read(); !errors.Is(err, errStatusSession) {
		t.Fatalf("accepted mismatched device: %+v, %v", got, err)
	}
	if _, uerr := h.ReadStatusSession(t.Context(), "unclaimed", "alice"); !errors.Is(uerr, os.ErrNotExist) {
		t.Fatalf("unclaimed device returned %v", uerr)
	}
	// The solo session is the store's "@solo" record.
	write(SoloSessionKey, map[string]any{"id": id, "run": run, "state": "ready"})
	if got, err = h.ReadStatusSession(t.Context(), "solo", "alice"); err != nil || got.ID != id {
		t.Fatalf("solo session: %+v, %v", got, err)
	}
}

func TestStatusSessionRejectsUntrustedRecord(t *testing.T) {
	for _, tc := range []string{"oversized", "duplicate", "no store", "store error"} {
		t.Run(tc, func(t *testing.T) {
			state := filepath.Join(t.TempDir(), "state")
			valid, err := json.Marshal(StatusSession{ID: "run", Device: "canary-core", Run: filepath.Join(state, "runs", "run"), State: "ready"})
			if err != nil {
				t.Fatal(err)
			}
			switch tc {
			case "oversized":
				valid = append(valid, strings.Repeat(" ", statusSessionLimit)...)
			case "duplicate":
				valid = append(valid[:len(valid)-1], []byte(`,"id":"run"}`)...)
			}
			store := book{sessions: map[string][]byte{"canary-core": valid}, fail: map[string]bool{"session:canary-core": tc == "store error"}}
			h := &StatusReads{State: state, Sessions: store}
			if tc == "no store" {
				h.Sessions = nil
			}
			got, err := h.ReadStatusSession(t.Context(), "canary-core", "alice")
			if err == nil || errors.Is(err, os.ErrNotExist) {
				t.Fatalf("untrusted session returned %+v, %v", got, err)
			}
		})
	}
}
