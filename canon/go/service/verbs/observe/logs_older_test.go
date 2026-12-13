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

// soloWorld is olderWorld with no session record at all and r-old, a run of device d2, the newest run on the box.
func soloWorld() *oracleWorld {
	w := olderWorld()
	delete(w.Sessions, "ready")
	for k, mtime := range map[string]float64{"runs/r-old": 1_700_000_050, "runs/r-live": 1_699_000_000} {
		e := w.World[k]
		e.Mtime = mtime
		w.World[k] = e
	}
	return w
}

// An agent session's "last run" is its own: with no device named, or on solo before its first session, the newest run on the box
// may be another session's, so the answer is not-found and names no run. A person's CLI keeps the newest run.
func TestAnAgentsLastRunIsNeverTheNewestRunOfAnother(t *testing.T) {
	t.Parallel()
	for _, device := range []string{"", "solo", "d9"} {
		got, code := askOlder(t, soloWorld(), "", `{"run":"last","launcher":true}`, device, true)
		if code == 0 || !strings.Contains(got, "not-found") || strings.Contains(got, "r-old") || strings.Contains(got, "launcher line") {
			t.Errorf("agent on %q: %d %s", device, code, got)
		}
	}
	for _, device := range []string{"", "solo"} {
		if got, code := askOlder(t, soloWorld(), "", `{"run":"last","launcher":true}`, device, false); code != 0 || !strings.Contains(got, "launcher line") {
			t.Errorf("person on %q: %d %s", device, code, got)
		}
	}
}
