//go:build linux

package session

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// pythonSession runs a snippet against frostline_session.py with the store's state folder.
func pythonSession(ctx context.Context, t *testing.T, store *Store, code string) *exec.Cmd {
	t.Helper()
	tools, err := filepath.Abs("../../../stack/tools")
	if err != nil {
		t.Fatal(err)
	}
	state := filepath.Dir(filepath.Dir(store.Root()))
	command := exec.CommandContext(ctx, "python3", "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1])\nimport frostline_session as SES\n"+code, tools) // #nosec G204 -- test oracle
	command.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + state, "XDG_STATE_HOME=" + state}
	return command
}

// TestRecordsAndLocksAreSharedWithPython keeps the Go store compatible with frostline_session.py, which the Python
// client still uses to read a session's device and to record the one `up --device auto` picked: each reads the other's
// records, Python keeps every field Go wrote, and both take the same record lock.
func TestRecordsAndLocksAreSharedWithPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	store := testStore(t)
	grace := 7
	if _, err := store.Start("py1", StartOptions{Kind: KindMCP, PID: os.Getpid(), Grace: &grace}); err != nil {
		t.Fatal(err)
	}
	write := pythonSession(t.Context(), t, store, `assert SES.set_device('py1', 'd9')`)
	if out, err := write.CombinedOutput(); err != nil {
		t.Fatalf("python writer: %v %s", err, out)
	}
	record := store.Read("py1")
	if record == nil || record.DeviceName() != "d9" || record.GraceS == nil || *record.GraceS != 7 || record.Kind != KindMCP ||
		record.PID == 0 || record.PIDStart == nil {
		t.Fatalf("Go read of a record Python changed: %+v", record)
	}
	read := pythonSession(t.Context(), t, store, `r = SES.read('py1'); print(r['device'], r['grace_s'], r['kind'])`)
	out, err := read.Output()
	if err != nil || strings.TrimSpace(string(out)) != "d9 7 mcp" {
		t.Fatalf("Python read of the Go record: %q %v", out, err)
	}

	// Python holds the record lock: Go waits for it.
	held := pythonSession(t.Context(), t, store, `import time
with SES.locked('py1'):
    print('held', flush=True)
    time.sleep(1.0)`)
	stdout, err := held.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = held.Start(); err != nil {
		t.Fatal(err)
	}
	if _, err = stdout.Read(make([]byte, 5)); err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	if _, err = store.Update("py1", func(r *Record) { r.Keep = true }); err != nil {
		t.Fatal(err)
	}
	if waited := time.Since(started); waited < 500*time.Millisecond {
		t.Fatalf("Go updated the record while Python held its lock (waited %v)", waited)
	}
	_ = held.Wait()
}
