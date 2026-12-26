package rn

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// keepRuns is how many run folders a device's state folder holds. A run folder is what a launch leaves behind (front.log,
// forward.log, events.jsonl, prewarm.json and result.json, the launch's last answer): older ones go when a new launch starts.
const keepRuns = 10

// resultKeys are what result.json keeps of a launch's answer: the whole of a successful `up` is several kilobytes of the
// box's launch receipt, and the small private-file reader stops at 4 KiB.
var resultKeys = []string{"ok", "error", "message", "next", "hint", "or", "run", "forward_log", "front_log", "device_started", "session",
	"device", "metro_url", "forwards", "failures", "session_kept"}

// writeResult puts the launch's answer in its run folder. It is best effort: the answer is also printed.
func writeResult(run string, result map[string]any) {
	kept := map[string]any{}
	for _, key := range resultKeys {
		if value, found := result[key]; found {
			kept[key] = value
		}
	}
	data, err := json.Marshal(kept)
	if err != nil || len(data) >= 4096 {
		return
	}
	_ = writePrivateText(filepath.Join(run, "result.json"), string(data)+"\n")
}

type runFolder struct {
	when time.Time
	path string
}

// runFolders lists the state folder's run-* folders, newest first. A link or a plain file named run-* is not one.
func runFolders(dir string) []runFolder {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	var out []runFolder
	for _, entry := range entries {
		if !entry.IsDir() || !strings.HasPrefix(entry.Name(), "run-") {
			continue
		}
		info, ierr := entry.Info()
		if ierr != nil || !info.IsDir() {
			continue
		}
		out = append(out, runFolder{path: filepath.Join(dir, entry.Name()), when: info.ModTime()})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].when.After(out[j].when) })
	return out
}

// pruneRuns removes the oldest run folders beyond keepRuns, never the one that is starting.
func pruneRuns(dir, current string) {
	for i, folder := range runFolders(dir) {
		if i >= keepRuns && folder.path != current {
			_ = os.RemoveAll(folder.path)
		}
	}
}

// lastRun is the newest run folder's recorded answer, for `rn status` when no session is running.
func lastRun(dir string) map[string]any {
	for _, folder := range runFolders(dir) {
		data, err := readPrivateText(filepath.Join(folder.path, "result.json"))
		if err != nil {
			continue
		}
		var result map[string]any
		if json.Unmarshal([]byte(data), &result) != nil {
			continue
		}
		out := map[string]any{"run": folder.path, "ok": ok(result), "at": folder.when.UTC().Format(time.RFC3339)}
		for _, key := range []string{"error", "message", "next", "hint", "or", "forward_log", "front_log", "device_started"} {
			if value, found := result[key]; found {
				out[key] = value
			}
		}
		return out
	}
	return nil
}
