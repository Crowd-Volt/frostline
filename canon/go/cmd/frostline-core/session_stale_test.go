package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/service"
)

// fakeSupervisor writes the /proc entry of one process: its command line and its real uid.
func fakeSupervisor(t *testing.T, proc string, uid int, argv ...string) {
	t.Helper()
	dir := filepath.Join(proc, "4242")
	leftFile(t, filepath.Join(dir, "cmdline"), strings.Join(argv, "\x00")+"\x00")
	leftFile(t, filepath.Join(dir, "status"), fmt.Sprintf("Name:\tx\nUid:\t%d\t%d\t%d\t%d\n", uid, uid, uid, uid))
}

// coreStart runs the session import as one core start does, and returns its refusal.
func coreStart(t *testing.T, database, state string, kit *olderKit) error {
	t.Helper()
	store, err := sqlite.Open(t.Context(), database, sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = store.Close() }()
	_, err = importLegacySessions(t.Context(), store, state, kit)
	return err
}

// REVIEW-1756 S1 (probe G): the state tree is writable by device code, so a leftover session.json holds the core back only
// when it can be a session: a supervisor the service user runs from the kit, or a record a moment old that names none yet.
func TestAStraySessionFileDoesNotStopTheCore(t *testing.T) {
	state := t.TempDir()
	database := filepath.Join(t.TempDir(), "s.sqlite")
	now := time.Now()
	kit := &olderKit{Procfs: "/proc", BootID: service.HostBootID(), Now: now, Home: "/opt/frostline", UID: uint32(os.Getuid())} //nolint:gosec // a uid
	if err := coreStart(t, database, state, kit); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(state, "frostline-agent", "devices", "zz", "session.json")
	stale := func(name, body string, k *olderKit) {
		t.Helper()
		leftFile(t, path, body)
		if err := coreStart(t, database, state, k); err != nil {
			t.Errorf("%s: the core did not start: %v", name, err)
		}
		if _, err := os.Lstat(path); !os.IsNotExist(err) {
			t.Errorf("%s: not moved aside: %v", name, err)
		}
		_ = os.Remove(path)
	}
	stale("t_up far in the future", `{"id":"x","state":"booting","t_up":1e12}`, kit)
	stale("t_up past the window", fmt.Sprintf(`{"id":"x","state":"booting","t_up":%d}`, now.Unix()+62), kit)
	stale("t_up before the window", fmt.Sprintf(`{"id":"x","state":"booting","t_up":%d}`, now.Unix()-601), kit)

	// a real process whose arguments only name a frostline.py: not the kit's, and not run as a script
	for name, script := range map[string]string{
		"another folder's frostline.py": "/tmp/not-the-kit/stack/tools/frostline.py",
		"the kit's path as an argument": "/opt/frostline/stack/tools/frostline.py",
	} {
		cmd := exec.CommandContext(t.Context(), "python3", "-c", "import time; time.sleep(30)", script, "_supervise", "y") //nolint:gosec // this test's own arguments
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		stale(name, fmt.Sprintf(`{"id":"y","state":"ready","supervisor_pid":%d,"supervisor_t":%d}`, cmd.Process.Pid, now.Unix()), kit)
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
	}

	proc := t.TempDir()
	fake := *kit
	fake.Procfs = proc
	fakeSupervisor(t, proc, os.Getuid()+1, "python3", "-B", "/opt/frostline/stack/tools/frostline.py", "_supervise", "y")
	stale("another user's process", `{"id":"y","state":"ready","supervisor_pid":4242}`, &fake)

	// with every quarantine name taken the file stays, and still holds nothing back
	leftFile(t, path, `{"id":"z","state":"ended"}`)
	for n := range 100 {
		name := path + quarantineSuffix
		if n > 0 {
			name += "." + strconv.Itoa(n)
		}
		leftFile(t, name, "")
	}
	if err := coreStart(t, database, state, kit); err != nil {
		t.Errorf("quarantine names taken: %v", err)
	}
}

// Every command line a kit's supervisor has holds the core back, and the refusal names the file to look at.
func TestALiveOlderSupervisorHoldsTheCore(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "frostline")
	kits := home + "-kits"
	must(t, os.MkdirAll(filepath.Join(kits, "new"), 0o700))
	must(t, os.Symlink(filepath.Join(kits, "new"), home))
	older := filepath.Join(kits, "old", "stack", "tools")
	cli := filepath.Join(older, "frostline.py")
	for name, argv := range map[string][]string{
		"spawned by up":         {"python3", "-B", cli, "_supervise", "y"},
		"before versioned kits": {"python3", "-B", home + "/stack/tools/frostline.py", "_supervise", "y"},
		"resumed":               {"/usr/bin/python3", "-B", cli, "_supervise", "y", "--resume-fd", "7"},
		"parked in the worker":  {older + "/resident-worker", "supervise", "--handoff-fd", "9", "--", "/usr/bin/python3", "-B", cli, "_supervise", "y"},
	} {
		t.Run(name, func(t *testing.T) {
			state, proc := t.TempDir(), t.TempDir()
			path := leftFile(t, filepath.Join(state, "frostline-agent", "devices", "alice", "session.json"),
				`{"id":"y","state":"ready","supervisor_pid":4242}`)
			fakeSupervisor(t, proc, os.Getuid(), argv...)
			err := coreStart(t, filepath.Join(t.TempDir(), "s.sqlite"), state,
				&olderKit{Procfs: proc, Now: time.Now(), Home: home, UID: uint32(os.Getuid())}) //nolint:gosec // a uid
			if err == nil || !strings.Contains(err.Error(), path) || !strings.Contains(err.Error(), "if no device is running, delete") ||
				strings.Contains(err.Error(), "roll back") {
				t.Fatalf("refusal: %v", err)
			}
		})
	}
}
