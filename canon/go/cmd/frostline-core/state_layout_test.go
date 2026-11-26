package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/service"
)

func TestInstalledAgentRegistryReaders(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	named := filepath.Join(state, "frostline-agent", "devices", "canary-core")
	solo := filepath.Join(state, "frostline-agent")
	stale := filepath.Join(state, "devices", "canary-core")
	for _, dir := range []string{named, stale} {
		must(t, os.MkdirAll(dir, 0o700))
	}
	// Older kits' owner.json files are not read: the store decides (REVIEW-1660 finding 4).
	must(t, os.WriteFile(filepath.Join(named, "owner.json"), []byte(`{"owner":"mallory"}`), 0o600))
	must(t, os.WriteFile(filepath.Join(stale, "owner.json"), []byte(`{"owner":"bob"}`), 0o600))
	for dir, id := range map[string]string{named: "named-session", solo: "solo-session", stale: "stale-session"} {
		body := fmt.Sprintf(`{"id":%q,"state":"ready","supervisor_pid":%d}`, id, os.Getpid())
		must(t, os.WriteFile(filepath.Join(dir, "session.json"), []byte(body), 0o600))
	}

	owners := testOwners(t)
	must(t, owners.SetOwner(t.Context(), sqlite.OwnerDevice, "canary-core", "alice"))
	h := hostfacts.Host{State: state, Owners: owners}
	if owner, found, err := h.Owner("canary-core"); err != nil || !found || owner != "alice" {
		t.Errorf("owner = %q, found = %t, err = %v", owner, found, err)
	}
	if live, err := service.Reconcile(state, time.Second); err != nil || live != 2 {
		t.Errorf("reconcile = %d, %v; want 2 live sessions", live, err)
	}
	for device, want := range map[wire.DeviceID]string{"canary-core": "named-session", "solo": "solo-session"} {
		if session, err := recordDeviceSession(t.Context(), state, device); err != nil || session.ID != want {
			t.Errorf("recording session for %s = %q, %v; want %q", device, session.ID, err, want)
		}
	}
}
