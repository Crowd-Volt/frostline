package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/status"
)

type humanCase struct {
	Sentence *string         `json:"sentence,omitempty"`
	Answer   json.RawMessage `json:"answer,omitempty"`
	UTF8     bool            `json:"utf8"`
}

// humanOracle renders the cases with the real frostline_human.
func humanOracle(t *testing.T, cases []humanCase) [][]string {
	t.Helper()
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
	return py
}

// The native status renders its answer as frostline_human.render('status', ...) does through the core: every branch
// of the status lines, the device label, frame sampling, a failed cache build, URL schemes and a stale-screen effect,
// with Unicode and ASCII marks.
func TestStatusHumanLinesMatchThePythonRenderer(t *testing.T) {
	t.Parallel()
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
	py := humanOracle(t, cases)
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

// The refusal's sentence is frostline_human._sentence: first letter up, a full stop unless it ends in . ? ! or ), the
// message stripped of Python's whitespace (REVIEW-1596 S3: never compared before).
func TestSentenceMatchesThePythonOne(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	inputs := []string{"device x is private to its owner", "ends with a bracket (x)", "a question?", "loud!", "done.",
		"", "\x1c\x1dlead and trail\x1e\x1f", "  spaced  ", "Already capital", "élan vital", "\u00a0nbsp", "x", "9 lives",
		"\u3000wide space", "ends with a colon:", "ßtraße", "ﬁx", "ǆemal"}
	cases := make([]humanCase, len(inputs))
	for i := range inputs {
		cases[i] = humanCase{Sentence: &inputs[i]}
	}
	py := humanOracle(t, cases)
	for i, in := range inputs {
		if got := status.Sentence(in); len(py[i]) != 1 || got != py[i][0] {
			t.Errorf("%q: go %q, py %q", in, got, py[i])
		}
	}
}

// The human lines of bodies the native handler itself built (ready, failed, ended, orphaned, unclaimed) are the ones
// the Python renderer prints for the same bodies (REVIEW-1596 S3).
func TestHumanLinesOfBuiltBodiesMatchThePythonRenderer(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	base := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "supervisor_pid": 7, "t_up": 100.0,
		"ready_at": 110.0, "boot_id": "b", "label": "rt1", "device_type": map[string]any{"name": "iPhone 17", "points": []int{402, 874}}}
	with := func(extra map[string]any) map[string]any {
		out := map[string]any{}
		for k, v := range base {
			out[k] = v
		}
		for k, v := range extra {
			out[k] = v
		}
		return out
	}
	type built struct {
		session map[string]any
		alive   bool
	}
	cases := []built{
		{with(map[string]any{"state": "ready"}), true},
		{with(map[string]any{"state": "ready", "variant": "lean", "bound_end": 4000.0}), true},
		{with(map[string]any{"state": "failed", "reason": "run-sh.log: the app did not start"}), false},
		{with(map[string]any{"state": "ended"}), false},
		{with(map[string]any{"state": "ready"}), false}, // its supervisor is gone: orphaned
		{with(map[string]any{"state": "relaunching"}), true},
		{nil, false}, // no session
	}
	bodies := make([]json.RawMessage, 0, len(cases))
	goLines := make([][]string, 0, len(cases))
	for _, b := range cases {
		for _, output := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
			deps := statusDeps{
				session: func(context.Context, string, string) (hostfacts.StatusSession, error) {
					if b.session == nil {
						return hostfacts.StatusSession{}, os.ErrNotExist
					}
					return session(t, b.session), nil
				},
				liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: b.alive} },
				profiles: func() ([]status.Profile, error) { return nil, nil },
				kit:      func() *string { return nil },
				facts:    statusFacts{},
				now:      func() time.Time { return time.Unix(200, 0) },
			}
			c := statusCall(t, "", false, "")
			c.Output = output
			var out statusOut
			c.Stdout = &out
			o, _ := statusHandler(deps)(t.Context(), c)
			if o.Err != nil {
				t.Fatalf("%v %v: %+v", b.session["state"], output, o.Err)
			}
			if output == wire.OutputJSON {
				bodies = append(bodies, json.RawMessage(out.String()))
			} else {
				lines := []string{}
				if text := strings.TrimSuffix(out.String(), "\n"); text != "" {
					lines = strings.Split(text, "\n")
				}
				goLines = append(goLines, lines)
			}
		}
	}
	oracle := make([]humanCase, len(bodies))
	for i, b := range bodies {
		oracle[i] = humanCase{Answer: b, UTF8: true}
	}
	py := humanOracle(t, oracle)
	for i := range bodies {
		if !reflect.DeepEqual(goLines[i], py[i]) {
			t.Errorf("case %d (%s):\n go %q\n py %q", i, bodies[i], goLines[i], py[i])
		}
	}
}

// The first letter a refusal's sentence starts with is upper-cased as Python's str.upper does it, for every character
// that has an upper case (the generated table holds the ones that become longer).
func TestUpperTableIsPythons(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", "-c",
		"import sys,json;print(json.dumps([chr(c) for c in range(sys.maxunicode+1) if 0xd800>c or c>0xdfff if chr(c).upper()!=chr(c)]))")
	raw, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	var chars []string
	if err := json.Unmarshal(raw, &chars); err != nil || len(chars) < 1000 {
		t.Fatalf("%v %d", err, len(chars))
	}
	cases := make([]humanCase, len(chars))
	for i := range chars {
		s := chars[i] + "x"
		cases[i] = humanCase{Sentence: &s}
	}
	py := humanOracle(t, cases)
	bad := 0
	for i := range chars {
		if got := status.Sentence(*cases[i].Sentence); len(py[i]) != 1 || got != py[i][0] {
			bad++
			if bad < 10 {
				r, _ := utf8.DecodeRuneInString(chars[i])
				t.Errorf("%U: go %q, py %q", r, got, py[i])
			}
		}
	}
	if bad > 0 {
		t.Errorf("%d of %d characters differ", bad, len(chars))
	}
}
