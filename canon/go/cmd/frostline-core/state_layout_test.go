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
		seedSession(t, owners, key, []byte(fmt.Sprintf(`{"id":%q,"state":"ready","supervisor_pid":%d}`, id, os.Getpid())))
	}
	must(t, owners.SetOwner(t.Context(), sqlite.OwnerDevice, "canary-core", "alice"))
	h := hostfacts.Host{State: state, Owners: owners}
	if owner, found, err := h.Owner("canary-core"); err != nil || !found || owner != "alice" {
		t.Errorf("owner = %q, found = %t, err = %v", owner, found, err)
	}
	// this test process stands in for both supervisors: a /proc whose entry for it names them
	proc := filepath.Join(t.TempDir(), fmt.Sprint(os.Getpid()))
	must(t, os.MkdirAll(proc, 0o700))
	must(t, os.WriteFile(filepath.Join(proc, "cmdline"), []byte("python3\x00/kit/frostline.py\x00_supervise\x00named-session\x00solo-session\x00"), 0o600))
	judge := service.Judge{Procfs: filepath.Dir(proc), Now: time.Now()}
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
