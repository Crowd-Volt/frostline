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

// TestRecordsAndLocksAreSharedWithPython keeps the Go store compatible with frostline_session.py, which still runs
// for the Python client and MCP: each reads the other's records, Go keeps every field Python wrote, and both take the
// same record lock and keeper lock.
func TestRecordsAndLocksAreSharedWithPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	store := testStore(t)
	write := pythonSession(t.Context(), t, store, `import os
SES.start('py1', grace=7, kind='mcp', pid=os.getpid())
SES.mark_left('py1', os.getpid())
SES.update('py1', gone_at=123.5)
SES.start(None, kind='cli')`)
	if out, err := write.CombinedOutput(); err != nil {
		t.Fatalf("python writer: %v %s", err, out)
	}
	record := store.Read("py1")
	if record == nil || record.GraceS == nil || *record.GraceS != 7 || record.Kind != KindMCP || record.PID == 0 ||
		record.PIDStart == nil || record.LeftAt == nil || record.LeftPID != record.PID || record.GoneAt == nil || *record.GoneAt != 123.5 {
		t.Fatalf("Go read of a Python record: %+v", record)
	}
	anonymous := 0
	for _, r := range store.List() {
		if r.Anon {
			anonymous++
		}
	}
	if anonymous != 1 {
		t.Fatalf("anonymous Python session not seen: %d", anonymous)
	}
	if ok, err := store.SetDevice("py1", "d9"); !ok || err != nil {
		t.Fatalf("set device: %v", err)
	}
	read := pythonSession(t.Context(), t, store, `r = SES.read('py1'); print(r['device'], r['grace_s'], r['gone_at'], r['left_pid'] == r['pid'], r['kind'])`)
	out, err := read.Output()
	if err != nil || strings.TrimSpace(string(out)) != "d9 7 123.5 True mcp" {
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

	// Python holds the keeper lock: Go starts no second keeper.
	keeper := pythonSession(t.Context(), t, store, `import fcntl, os, time
fd = os.open(SES.path_of('py1').with_suffix('.keeper.lock'), os.O_CREAT | os.O_RDWR, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print('held', flush=True)
time.sleep(5)`)
	keeperOut, err := keeper.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := keeper.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = keeper.Process.Kill(); _ = keeper.Wait() }()
	if _, err := keeperOut.Read(make([]byte, 5)); err != nil {
		t.Fatal(err)
	}
	if started, err := store.StartKeeper(t.Context(), "py1", "/bin/false"); started || err != nil {
		t.Fatalf("a second keeper started beside Python's: %t %v", started, err)
	}
}
