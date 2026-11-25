package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"

	"frostline/domain/status"
)

type humanCase struct {
	Answer json.RawMessage `json:"answer"`
	UTF8   bool            `json:"utf8"`
}

// The native status renders its answer as frostline_human.render('status', ...) does through the core: every branch
// of the status lines, the device label, frame sampling, a failed cache build, URL schemes and a stale-screen effect,
// with Unicode and ASCII marks.
func TestStatusHumanLinesMatchThePythonRenderer(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	answers := []string{
		`{"ok":true,"state":"none","session":null}`,
		`{"ok":true,"state":"none"}`,
		`{"ok":true,"state":"ready","session":"agent-1","uptime_s":75.4,"remaining_s":3599.5,"profile":"lean",` +
			`"device_type":{"name":"iPhone 17","points":[402,874]}}`,
		`{"ok":true,"state":"ready","session":"agent-2","uptime_s":7200.6,"remaining_s":null,"profile":"warm"}`,
		`{"ok":true,"state":"ready","session":"agent-3","uptime_s":null,"remaining_s":0,"device_type":{"name":"","points":[1,2]}}`,
		`{"ok":true,"state":"ready","session":"agent-4","uptime_s":30,"device_type":{"name":"X","points":[393.7,852.2]},` +
			`"label":"rt1","device":"d1"}`,
		`{"ok":true,"state":"app-exited","session":"agent-5","app_gone":"the app (pid 42)","next":"frostline relaunch",` +
			`"app_exit":{"observed_at":"12:00:01","exit_status":3,"log_tail":["fatal: x","bye"]}}`,
		`{"ok":true,"state":"ended","session":"agent-6","server_died":"darlingserver","next":"frostline up",` +
			`"app_exit":{"observed_at":"t","exit_signal":"SIGKILL"}}`,
		`{"ok":true,"state":"ended","session":"agent-7","app_exit":{}}`,
		`{"ok":true,"state":"failed","session":"agent-8","reason":"supervisor exited"}`,
		`{"ok":true,"state":"failed","session":"agent-9","reason":null}`,
		`{"ok":true,"state":"orphaned","session":"agent-10","label":"rt2"}`,
		`{"ok":true,"state":"relaunching","session":"agent-11","frame_budget":{"active":true,"throttled_ms":1234}}`,
		`{"ok":true,"state":"launching","session":"agent-12","frame_budget":{"active":false,"throttled_ms":5}}`,
		`{"ok":true,"state":"ready","session":"agent-13","uptime_s":1,"shared_cache":{"background":"failed","ready":false,` +
			`"note":"the cache build failed","next":"frostline setup"}}`,
		`{"ok":true,"state":"ready","session":"agent-14","uptime_s":1,"shared_cache":{"background":"failed","ready":true,"note":"n","next":"x"}}`,
		`{"ok":true,"state":"ready","session":"agent-15","uptime_s":1,"url_schemes":["demo","demo2"],` +
			`"fixture_routes":["demo://a","demo://b"]}`,
		`{"ok":true,"state":"ready","session":"agent-16","uptime_s":1,"effect":{"screen_may_be_stale":true,"note":"n","check":"c"}}`,
		`{"ok":true,"state":"ready","session":"agent-17","uptime_s":59.5,"remaining_s":60.5}`,
		`{"ok":true,"state":"waitING-For-Home","session":"agent-18"}`,
	}
	var cases []humanCase
	for _, a := range answers {
		for _, utf8 := range []bool{true, false} {
			cases = append(cases, humanCase{Answer: json.RawMessage(a), UTF8: utf8})
		}
	}
	in, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "status_human_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(in)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var py [][]string
	if jerr := json.Unmarshal(raw, &py); jerr != nil || len(py) != len(cases) {
		t.Fatalf("oracle output: %v", jerr)
	}
	for i, c := range cases {
		marks := status.ASCIIMarks
		if c.UTF8 {
			marks = status.UnicodeMarks
		}
		got := status.HumanLines(marks, c.Answer)
		if got == nil {
			got = []string{}
		}
		if !reflect.DeepEqual(got, py[i]) {
			t.Errorf("case %d (%s, utf8 %v):\n go %q\n py %q", i, c.Answer, c.UTF8, got, py[i])
		}
	}
}
