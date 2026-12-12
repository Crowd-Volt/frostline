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

// The tree's stop notes itself in the run's stop-requests.jsonl as the stopping process: its own pid and uid, its own command
// name (the core's, where lab_down.py said "lab_down.py"), the verb down, its parent's command name, and the session it named
// as addressed (where lab_down.py said {"device":"default"}); the record's stop_by is the same request.
func TestTheTreesStopNoteNamesTheStoppingProcessItsParentAndTheSessionAddressed(t *testing.T) {
	state := t.TempDir()
	runs := filepath.Join(state, "runs")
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

// labStopped stops session s1 on the lab's own layout (state apart from the runs, which sit under the tree: stack/runs) whose record
// names run(runs) as its run folder, after set(runs) has made what the test needs in the runs folder. It returns the runs folder.
func labStopped(t *testing.T, run func(runs string) string, set func(runs string)) string {
	t.Helper()
	state := t.TempDir()
	runs := filepath.Join(t.TempDir(), "stack", "runs")
	if err := os.MkdirAll(runs, 0o750); err != nil {
		t.Fatal(err)
	}
	set(runs)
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
	live, _ := json.Marshal(map[string]any{"id": "s1", "state": "ready", "run": run(runs), "supervisor_pid": sup.Process.Pid,
		"supervisor_t": now, "t_up": now, "boot_id": strings.TrimSpace(string(boot))})
	(&treeStore{doc: string(live)}).serve(t)
	var out bytes.Buffer
	if code := labstop.Main(t.Context(), []string{"--state", state, "--runs", runs, "--timeout", "20", "--session", "s1"}, &out, treeDown); code != 0 {
		t.Fatalf("stop: %d %s", code, out.String())
	}
	return runs
}

func mustMkdir(t *testing.T, p string) {
	t.Helper()
	if err := os.MkdirAll(p, 0o750); err != nil {
		t.Fatal(err)
	}
}

// L3c-d: the lab's runs are the tree's (stack/runs), never STATE/runs; the stop's note is written into the record's run folder
// there, as lab_down.py wrote it, and by the same rules as in STATE/runs.
func TestTheTreesStopNoteIsWrittenInTheRunFolderOfTheLabsOwnLayout(t *testing.T) {
	runs := labStopped(t, func(runs string) string { return filepath.Join(runs, "s1") }, func(runs string) { mustMkdir(t, filepath.Join(runs, "s1")) })
	raw, err := os.ReadFile(filepath.Join(runs, "s1", "stop-requests.jsonl")) //nolint:gosec // the test's own temp tree
	if err != nil || !strings.Contains(string(raw), `"action":"stop"`) {
		t.Fatalf("no stop note in the run folder: %q %v", raw, err)
	}
	if st, err := os.Stat(filepath.Join(runs, "s1", "stop-requests.jsonl")); err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("the note's mode: %v %v", st, err)
	}
}

// A run folder that is a link (the guest cannot make one, but the rule is the same as for STATE/runs) is not followed: the note is
// dropped and the link's target gets nothing.
func TestALinkAsTheRunFolderOfTheLabsLayoutIsNotFollowed(t *testing.T) {
	elsewhere := t.TempDir()
	labStopped(t, func(runs string) string { return filepath.Join(runs, "s1") }, func(runs string) {
		if err := os.Symlink(elsewhere, filepath.Join(runs, "s1")); err != nil {
			t.Fatal(err)
		}
	})
	if entries, _ := os.ReadDir(elsewhere); len(entries) != 0 {
		t.Fatalf("the note went through the link: %v", entries)
	}
}

// A link at stop-requests.jsonl, to a file or to a dangling name, is not followed either.
func TestALinkAsTheStopNoteOfTheLabsLayoutIsNotFollowed(t *testing.T) {
	target := filepath.Join(t.TempDir(), "victim")
	if err := os.WriteFile(target, []byte("keep\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	dangling := filepath.Join(t.TempDir(), "created")
	for _, to := range []string{target, dangling} {
		labStopped(t, func(runs string) string { return filepath.Join(runs, "s1") }, func(runs string) {
			mustMkdir(t, filepath.Join(runs, "s1"))
			if err := os.Symlink(to, filepath.Join(runs, "s1", "stop-requests.jsonl")); err != nil {
				t.Fatal(err)
			}
		})
	}
	if got, _ := os.ReadFile(target); string(got) != "keep\n" { //nolint:gosec // the test's own temp file
		t.Fatalf("the note went through the link: %q", got)
	}
	if _, err := os.Lstat(dangling); !os.IsNotExist(err) {
		t.Fatalf("the note created the link's target: %v", err)
	}
}
