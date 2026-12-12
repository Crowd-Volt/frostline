package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/service"
)

func TestInstalledAgentRegistryReaders(t *testing.T) {
	t.Parallel()
	state := filepath.Join(t.TempDir(), "var", "lib", "frostline")
	named := filepath.Join(state, "frostline-agent", "devices", "canary-core")
	stale := filepath.Join(state, "devices", "canary-core")
	for _, dir := range []string{named, stale} {
		must(t, os.MkdirAll(dir, 0o700))
	}
	// Older kits' owner.json and session.json files are not read: the store decides (REVIEW-1660 finding 4).
	must(t, os.WriteFile(filepath.Join(named, "owner.json"), []byte(`{"owner":"mallory"}`), 0o600))
	must(t, os.WriteFile(filepath.Join(stale, "owner.json"), []byte(`{"owner":"bob"}`), 0o600))
	must(t, os.WriteFile(filepath.Join(stale, "session.json"), []byte(`{"id":"stale-session","state":"ready"}`), 0o600))

	owners := testOwners(t)
	for key, id := range map[string]string{"canary-core": "named-session", sqlite.SoloSession: "solo-session"} {
		// this test process stands in for both supervisors, known by its pidfs inode
		seedSession(t, owners, key, []byte(fmt.Sprintf(`{"id":%q,"state":"ready","supervisor_pid":%d,"supervisor_ino":%d}`, id, os.Getpid(), selfIno(t))))
	}
	judge := service.Judge{Now: time.Now()}
	if live, ended, err := service.Reconcile(t.Context(), owners, owners, judge, time.Second); err != nil || live != 2 || ended != 0 {
		t.Errorf("reconcile = %d live, %d ended, %v; want 2 live sessions", live, ended, err)
	}
	for device, want := range map[wire.DeviceID]string{"canary-core": "named-session", "solo": "solo-session"} {
		if session, err := recordDeviceSession(t.Context(), owners, device); err != nil || session.ID != want {
			t.Errorf("recording session for %s = %q, %v; want %q", device, session.ID, err, want)
		}
	}
	if _, err := recordDeviceSession(t.Context(), owners, "stale"); err == nil {
		t.Error("a session file outside the store was read")
	}
}
