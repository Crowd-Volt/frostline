package observeverbs

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

// olderWorld is a box whose store keeps the launch of r-old, a run of alice's on the device d1 that is no longer d1's last: its
// session record is gone, and the folder of its run still holds a copy of that record which names another launch.
func olderWorld() *oracleWorld {
	w := reviewWorld(map[string]string{
		"runs": "/", "runs/r-old": "/", "runs/r-live": "/", "runs/r-old/run-sh.log": "launcher line\n",
		"runs/r-old/session.json":  `{"id":"x","run":"/s/runs/r-old","app_run":"/s/demoapp-launch/r/L-other","device":"d2"}`,
		"demoapp-launch/r/L-old": "/", "demoapp-launch/r/L-old/stderr.log": "old app stderr\n",
		"demoapp-launch/r/L-old/stdout.log": "old app stdout\n", "demoapp-launch/r/L-old/tccd.stderr": "old helper\n",
		"demoapp-launch/r/L-other": "/", "demoapp-launch/r/L-other/stderr.log": "another's app\n",
	})
	delete(w.Stored, ports.SoloSession)
	w.Owners["r-old"], w.Owners["d1"], w.Owners["d2"] = "alice", "alice", "alice"
	w.Launches = map[string]ports.RunLaunch{"r-old": {AppRun: model.NewGuestPath("/s/demoapp-launch/r/L-old"), Device: "d1"}}
	return w
}

func askOlder(t *testing.T, w *oracleWorld, account, args, device string, codeMode bool) (string, int) {
	t.Helper()
	c := &oracleCase{Session: "none", Args: json.RawMessage(args), Device: device, OwnerOnly: codeMode}
	if account != "" {
		c.Team = []any{account, false}
	}
	got, code := logsReply(t, w, c)
	whole, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(whole), "another's") {
		t.Errorf("%s as %q served another launch's log: %s", args, account, whole)
	}
	return string(whole), code
}

func TestLogsOfAnOlderRunComeFromTheLaunchTheStoreRecorded(t *testing.T) {
	t.Parallel()
	for _, account := range []string{"", "alice"} {
		for args, want := range map[string]string{
			`{"run":"r-old","native":true}`:     `"old app stderr"`,
			`{"run":"r-old","app_stdout":true}`: `"old app stdout"`,
			`{"run":"r-old","service":"tccd"}`:  `"old helper"`,
			`{"run":"r-old","launcher":true}`:   `"launcher line"`,
		} {
			if got, code := askOlder(t, olderWorld(), account, args, "d1", false); code != 0 || !strings.Contains(got, want) {
				t.Errorf("%q %s: %d %s", account, args, code, got)
			}
		}
	}
}

// A run the caller may not read answers exactly as one that does not exist, whether or not the store kept its launch.
func TestAnOlderRunOfAnotherMemberIsRefusedAsAMissingOne(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"run":"%s","native":true}`, `{"run":"%s","app_stdout":true}`, `{"run":"%s","launcher":true}`,
		`{"run":"%s","service":"list"}`, `{"run":"%s","service":"tccd"}`, `{"run":"%s","native":true,"grep":"old"}`} {
		missing, missingCode := askOlder(t, olderWorld(), "bob", strings.Replace(args, "%s", "r-none", 1), "", false)
		for name, change := range map[string]func(*oracleWorld){
			"recorded":     func(*oracleWorld) {},
			"no launch":    func(w *oracleWorld) { w.Launches = nil },
			"no owner":     func(w *oracleWorld) { delete(w.Owners, "r-old") },
			"on my device": func(w *oracleWorld) { w.Owners["d1"] = "bob" },
		} {
			w := olderWorld()
			change(w)
			got, code := askOlder(t, w, "bob", strings.Replace(args, "%s", "r-old", 1), "", false)
			if want := strings.ReplaceAll(missing, "r-none", "r-old"); code != missingCode || got != want {
				t.Errorf("%s, %s:\n got  %d %s\n want %d %s", name, args, code, got, missingCode, want)
			}
		}
	}
}

// With no owner or no recorded launch there is no way to the app's log: the run folder's own copy of its record is no authority.
func TestWithoutARecordedLaunchAnOlderRunHasNoAppLog(t *testing.T) {
	t.Parallel()
	w := olderWorld()
	w.Launches = nil
	got, code := askOlder(t, w, "alice", `{"run":"r-old","native":true}`, "d1", false)
	if code == 0 || !strings.Contains(got, "has no session record, so its app log cannot be located") || strings.Contains(got, "old app") {
		t.Errorf("%d %s", code, got)
	}
}

// Code Mode reads only the selected device: an older run's device is the recorded one.
func TestCodeModeChecksAnOlderRunsRecordedDevice(t *testing.T) {
	t.Parallel()
	if got, code := askOlder(t, olderWorld(), "alice", `{"run":"r-old","native":true}`, "d1", true); code != 0 {
		t.Errorf("on its own device: %d %s", code, got)
	}
	if got, code := askOlder(t, olderWorld(), "alice", `{"run":"r-old","native":true}`, "d2", true); code == 0 || strings.Contains(got, "old app") {
		t.Errorf("from another device: %d %s", code, got)
	}
}
