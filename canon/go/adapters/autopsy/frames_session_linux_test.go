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

// A device can replace its own prefix folder with a link to another device's prefix under the same state folder. The session record
// still names its own frames path, so the path is inside the state folder after the link is followed: the engine must refuse it as
// a root, while the same layout with no link is read.
func TestEngineRefusesFramesBehindALinkedPrefix(t *testing.T) {
	for _, linked := range []bool{false, true} {
		t.Run(map[bool]string{false: "plain", true: "linked-prefix"}[linked], func(t *testing.T) {
			state := t.TempDir()
			runs := filepath.Join(state, "runs")
			run := filepath.Join(runs, "r1")
			own := filepath.Join(state, "dn-0000000a", "p")
			other := filepath.Join(state, "dn-0000000b", "p")
			for path, body := range map[string]string{
				filepath.Join(run, "stderr.log"):                 "app started\n",
				filepath.Join(other, "frames", "lsd.stderr"):     "syscall 1005 ENOSYS otherdevice4725\n",
				filepath.Join(own+".real", "frames", "x.stderr"): "syscall 1006 ENOSYS owndevice4726\n",
			} {
				if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			target := own + ".real"
			if linked {
				target = other
			}
			if err := os.Symlink(target, own); err != nil {
				t.Fatal(err)
			}
			if !linked { // the plain layout: the device's own prefix is a folder
				if err := os.Remove(own); err != nil {
					t.Fatal(err)
				}
				if err := os.Rename(target, own); err != nil {
					t.Fatal(err)
				}
			}
			active, err := json.Marshal(map[string]string{"id": "s1", "run": run, "frames": filepath.Join(own, "frames")})
			if err != nil {
				t.Fatal(err)
			}
			e := &autopsy.Engine{Now: time.Now, Seconds: 30}
			answer, err := e.Analyze(context.Background(), &ports.AutopsyRequest{RunDir: run, State: state, Runs: runs, Active: active})
			if err != nil || answer.Error != "" {
				t.Fatalf("autopsy: %v %s %s", err, answer.Error, answer.Message)
			}
			got := string(answer.Result)
			if strings.Contains(got, "otherdevice4725") {
				t.Fatalf("read another device's frames through the linked prefix: %.600s", got)
			}
			if !linked && !strings.Contains(got, "owndevice4726") {
				t.Fatalf("the device's own frames folder was not read: %.600s", got)
			}
		})
	}
}
