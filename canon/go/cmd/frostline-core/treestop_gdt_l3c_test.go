package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/cli/labstop"
)

var gdtL3cCommRE = regexp.MustCompile(`[^\p{L}\p{N}_.+-]`)

func gdtL3cComm(t *testing.T, pid int) string {
	t.Helper()
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/comm")
	if err != nil {
		t.Fatal(err)
	}
	return gdtL3cCommRE.ReplaceAllString(strings.TrimSpace(string(b)), "?")
}

// (The note is written only for a run directly in the state's runs folder: the lab's own layout is the ruling test's.)
// The tree's stop notes itself in the run's stop-requests.jsonl as the stopping process: its own pid and uid, its own command
// name (the core's, where lab_down.py said "lab_down.py"), the verb down, its parent's command name, and the session it named
// as addressed (where lab_down.py said {"device":"default"}); the record's stop_by is the same request.
func TestTheTreesStopNoteNamesTheStoppingProcessItsParentAndTheSessionAddressed(t *testing.T) {
	state := t.TempDir()
	runs := filepath.Join(state, "runs") // the layout the note can reach (see the ruling test for the lab's own)
	if err := os.MkdirAll(filepath.Join(runs, "s1"), 0o750); err != nil {
		t.Fatal(err)
	}
	stopFile := filepath.Join(state, "frostline-agent", "stop-s1")
	if err := os.MkdirAll(filepath.Dir(stopFile), 0o700); err != nil {
		t.Fatal(err)
	}
	sup := exec.CommandContext(t.Context(), "bash", "-c", `while [ ! -e "$0" ]; do sleep 0.05; done`, stopFile, "frostline.py", "_supervise", "s1") //nolint:gosec // the test's own fixture
	if err := sup.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan struct{})
	go func() { _ = sup.Wait(); close(exited) }()
	t.Cleanup(func() { _ = sup.Process.Kill(); <-exited })
	boot, _ := os.ReadFile("/proc/sys/kernel/random/boot_id")
	now := float64(time.Now().Unix()) - 1
	live, _ := json.Marshal(map[string]any{"id": "s1", "state": "ready", "run": filepath.Join(runs, "s1"), "supervisor_pid": sup.Process.Pid,
		"supervisor_t": now, "t_up": now, "boot_id": strings.TrimSpace(string(boot))})
	store := &treeStore{doc: string(live)}
	store.serve(t)

	var out bytes.Buffer
	if code := labstop.Main(t.Context(), []string{"--state", state, "--runs", runs, "--timeout", "20", "--session", "s1"}, &out, treeDown); code != 0 {
		t.Fatalf("stop: %d %s", code, out.String())
	}
	raw, err := os.ReadFile(filepath.Join(runs, "s1", "stop-requests.jsonl")) //nolint:gosec // the test's own temp tree
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(string(raw)), "\n")
	if len(lines) != 1 {
		t.Fatalf("stop notes: %q", raw)
	}
	var note map[string]any
	if err := json.Unmarshal([]byte(lines[0]), &note); err != nil {
		t.Fatal(err)
	}
	addressed, _ := json.Marshal(note["addressed"])
	want := map[string]any{"verb": "down", "action": "stop", "session": "s1", "pid": float64(os.Getpid()), "uid": float64(os.Getuid()),
		"command": gdtL3cComm(t, os.Getpid()), "parent": gdtL3cComm(t, os.Getppid()), "why": "lab route: the tree's own launch"}
	for k, v := range want {
		if note[k] != v {
			t.Errorf("note %s = %v, want %v (%s)", k, note[k], v, lines[0])
		}
	}
	if string(addressed) != `{"session":"s1"}` {
		t.Errorf("addressed %s", addressed)
	}
	var rec map[string]any
	if err := json.Unmarshal([]byte(store.record()), &rec); err != nil {
		t.Fatal(err)
	}
	by, _ := rec["stop_by"].(map[string]any)
	if by["command"] != want["command"] || by["parent"] != want["parent"] || by["verb"] != "down" {
		t.Errorf("stop_by %v", by)
	}
}
