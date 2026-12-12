//go:build linux && rootruling

package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/cli/labstop"
)

// RULING L3c-d: the lab's runs are the tree's (stack/runs), never STATE/runs, so the stop note is dropped silently (noteStop
// reads only STATE/runs/<sid>; Stopper.Runs is not used there); lab_down.py wrote it into the record's run folder.
func TestTheTreesStopNoteIsWrittenInTheRunFolderOfTheLabsOwnLayout(t *testing.T) {
	state := t.TempDir()
	runs := filepath.Join(t.TempDir(), "stack", "runs") // the lab: state in /run/ios-linux-lab-1000, runs under the tree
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
	(&treeStore{doc: string(live)}).serve(t)
	var out bytes.Buffer
	if code := labstop.Main(t.Context(), []string{"--state", state, "--runs", runs, "--timeout", "20", "--session", "s1"}, &out, treeDown); code != 0 {
		t.Fatalf("stop: %d %s", code, out.String())
	}
	if _, err := os.Stat(filepath.Join(runs, "s1", "stop-requests.jsonl")); err != nil {
		t.Fatalf("no stop note in the run folder: %v", err)
	}
}
