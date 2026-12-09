package autopsy_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/autopsy"
	"frostline/ports"
)

// Through the engine, as `frostline autopsy` runs it for a live session: the session record names its frames folder, which the
// engine adds as a root. A relaunched job's environment dump (lsd.1-spawn-env.txt) and a dotfile in a subfolder are never
// quoted; the daemon's own log beside them is. The rule is the file's name, whatever root reaches the folder first: here also
// when the session's app_run names the same folder, so the root that reads it is "app_run", not "frames".
func TestEngineNeverQuotesEnvironmentFilesOfALiveSession(t *testing.T) {
	for _, sameAsAppRun := range []bool{false, true} {
		t.Run(map[bool]string{false: "frames", true: "frames-is-app-run"}[sameAsAppRun], func(t *testing.T) {
			engineCase(t, sameAsAppRun)
		})
	}
}

func engineCase(t *testing.T, sameAsAppRun bool) {
	t.Helper()
	state := t.TempDir()
	runs := filepath.Join(state, "runs")
	run := filepath.Join(runs, "r1")
	frames := filepath.Join(state, "devices", "d1", "frames")
	files := map[string]string{
		filepath.Join(run, "stderr.log"):                      "app started\n",
		filepath.Join(frames, "lsd.1-spawn-env.txt"):          "FROSTLINE_CHILD_ENV_API=syscall 1001 ENOSYS relaunchdump4721\n",
		filepath.Join(frames, "jobs", ".fl-child-args"):       "syscall 1002 ENOSYS nesteddot4722\n",
		filepath.Join(frames, "jobs", "vs_x.3-spawn-env.txt"): "API\tsyscall 1003 ENOSYS nesteddump4723\n",
		filepath.Join(frames, "lsd.stderr"):                   "syscall 1004 ENOSYS daemonlog4724\n",
	}
	for path, body := range files {
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	session := map[string]string{"id": "s1", "run": run, "frames": frames}
	if sameAsAppRun {
		session["app_run"] = frames
	}
	active, err := json.Marshal(session)
	if err != nil {
		t.Fatal(err)
	}
	e := &autopsy.Engine{Now: time.Now, Seconds: 30}
	answer, err := e.Analyze(context.Background(), &ports.AutopsyRequest{RunDir: run, State: state, Runs: runs, Active: active})
	if err != nil || answer.Error != "" {
		t.Fatalf("autopsy: %v %s %s", err, answer.Error, answer.Message)
	}
	got := string(answer.Result)
	if !strings.Contains(got, "daemonlog4724") {
		t.Fatalf("the session's frames folder was not read: %.600s", got)
	}
	for _, marker := range []string{"relaunchdump4721", "nesteddot4722", "nesteddump4723"} {
		if strings.Contains(got, marker) {
			t.Errorf("autopsy quoted %s: %.600s", marker, got)
		}
	}
}
