package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/cli/local"
)

// fakeDown is the front as session teardown sees it: it logs its arguments and answers like down.
const fakeDown = `#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_DOWN_LOG"], "a") as log:
    log.write(json.dumps([a for a in sys.argv[1:]]) + "\n")
answer = os.environ.get("FAKE_DOWN_ANSWER", '{"ok": true, "cmd": "down"}')
print(answer)
sys.exit(int(os.environ.get("FAKE_DOWN_EXIT", "0")))
`

type sessionStep struct {
	env   map[string]string
	args  []string
	human bool
}

// anonymousID stands for the id the last anonymous `session start` printed, which differs per run.
const anonymousID = "<anon>"

func sessionSteps() []sessionStep {
	lane := map[string]string{"FROSTLINE_SESSION": "lane1"}
	return []sessionStep{
		{args: []string{"session", "start", "--name", "lane1", "--grace", "30"}},
		{args: []string{"session", "list"}, env: lane},
		{args: []string{"session"}, env: lane, human: true},
		{args: []string{"use"}, env: lane},
		{args: []string{"use", "d2"}, env: lane},
		{args: []string{"use"}, env: lane, human: true},
		{args: []string{"use", "--clear"}, env: lane},
		{args: []string{"use", "d3"}, env: lane, human: true},
		{args: []string{"use", "--clear"}, env: lane, human: true},
		{args: []string{"use", "bad!name"}, env: lane},
		{args: []string{"use", "auto"}, env: lane},
		{args: []string{"use", "-x"}, env: lane},
		{args: []string{"use"}},
		{args: []string{"use"}, env: map[string]string{"FROSTLINE_SESSION": "fresh2"}},
		{args: []string{"session", "start", "--grace", "x"}},
		{args: []string{"session", "start", "--grace", "2"}},
		{args: []string{"session", "start", "--name", "bad_name"}},
		{args: []string{"session", "start", "--name", ""}},
		{args: []string{"session", "start", "--grace", "60"}},
		{args: []string{"session", "end", anonymousID}},
		{args: []string{"session", "start", "--bogus"}},
		{args: []string{"session", "start", "--keep", "--name", "kept1"}, human: true},
		{args: []string{"session", "bogus"}},
		{args: []string{"session", "end", "nosuch"}},
		{args: []string{"session", "end"}},
		{args: []string{"session", "end", "lane1"}},
		{args: []string{"session", "start", "--name", "lane2"}, human: true},
		{args: []string{"session", "end", "lane2"}, human: true},
		{args: []string{"session", "list"}, human: true},
		{args: []string{"session", "list"}},
	}
}

type observed struct {
	Stdout string
	Stderr string
	JSON   []map[string]any
	Code   int
}

// volatile drops values that differ between two runs: creation times.
func volatile(value any) any {
	switch typed := value.(type) {
	case map[string]any:
		out := map[string]any{}
		for key, item := range typed {
			if key == "created" {
				continue
			}
			out[key] = volatile(item)
		}
		return out
	case []any:
		out := make([]any, len(typed))
		for i, item := range typed {
			out[i] = volatile(item)
		}
		return out
	default:
		return value
	}
}

func parseJSONLines(text string) []map[string]any {
	var out []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(text), "\n") {
		var row map[string]any
		if json.Unmarshal([]byte(line), &row) == nil {
			if cleaned, ok := volatile(row).(map[string]any); ok {
				out = append(out, cleaned)
			}
		}
	}
	return out
}

// maskID replaces a run's anonymous session id so the two runtimes' outputs compare.
func maskID(o observed, id string) observed {
	if id == "" {
		return o
	}
	o.Stdout = strings.ReplaceAll(o.Stdout, id, anonymousID)
	o.Stderr = strings.ReplaceAll(o.Stderr, id, anonymousID)
	o.JSON = parseJSONLines(o.Stdout)
	return o
}

func writeFakeDown(t *testing.T) (string, string) {
	t.Helper()
	dir := t.TempDir()
	script := filepath.Join(dir, "frostline")
	err := os.WriteFile(script, []byte(fakeDown), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	return script, filepath.Join(dir, "down.log")
}

func runGoSession(t *testing.T, state, self, log string, step sessionStep) observed {
	t.Helper()
	env := map[string]string{"XDG_STATE_HOME": state, "FAKE_DOWN_LOG": log}
	for key, value := range step.env {
		env[key] = value
	}
	t.Setenv("FAKE_DOWN_LOG", log)
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(key string) string { return env[key] },
		lookupEnv: func(key string) (string, bool) { value, ok := env[key]; return value, ok },
		isTeam:    func() bool { return false }, executable: self,
		legacy: func(string, []string) int { t.Errorf("%v reached the legacy route", step.args); return 125 },
		client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
	args := step.args
	if !step.human {
		args = append([]string{"--json"}, args...)
	} else {
		env["FROSTLINE_OUTPUT"] = "human"
	}
	code := app.run(t.Context(), args)
	return observed{JSON: parseJSONLines(stdout.String()), Stdout: stdout.String(), Stderr: stderr.String(), Code: code}
}

const pythonSession = `
import json, os, sys
tools, extensions, verb, human = sys.argv[1:5]
sys.path[:0] = [extensions, tools]
import workflows
argv = json.loads(sys.argv[5])
handler = workflows.use_as_caller if verb == "use" else workflows.session_as_caller
kwargs = {} if verb == "use" else {"client": os.environ["FAKE_CLIENT"]}
sys.exit(handler(argv, human != "1", **kwargs))
`

func runPythonSession(t *testing.T, state, self, log string, step sessionStep) observed {
	t.Helper()
	stack, _ := filepath.Abs("../../../stack")
	if root := os.Getenv("FROSTLINE_SESSION_ORACLE_STACK"); root != "" {
		stack = root
	}
	tools, extensions := filepath.Join(stack, "tools"), filepath.Join(stack, "extensions")
	human := "0"
	if step.human {
		human = "1"
	}
	argv, _ := json.Marshal(step.args)
	command := exec.CommandContext(t.Context(), "python3", "-B", "-c", pythonSession, tools, extensions, step.args[0], human, string(argv)) // #nosec G204 -- test oracle
	command.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + state, "XDG_STATE_HOME=" + state, "FAKE_DOWN_LOG=" + log, "FAKE_CLIENT=" + self}
	for key, value := range step.env {
		command.Env = append(command.Env, key+"="+value)
	}
	var stdout, stderr bytes.Buffer
	command.Stdout, command.Stderr = &stdout, &stderr
	err := command.Run()
	code := 0
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit):
		code = exit.ExitCode()
	case err != nil:
		t.Fatal(err)
	}
	return observed{JSON: parseJSONLines(stdout.String()), Stdout: stdout.String(), Stderr: stderr.String(), Code: code}
}

// sessionRun is one runtime's pass through sessionSteps: every step's observation, the teardown commands and the
// records left, with the anonymous id masked and creation times dropped.
type sessionRun struct {
	Records map[string]any `json:"records"`
	Down    string         `json:"down"`
	Steps   []observed     `json:"steps"`
}

func runSteps(t *testing.T, run func(state, self, log string, step sessionStep) observed) sessionRun {
	t.Helper()
	state := t.TempDir()
	self, log := writeFakeDown(t)
	var anon string
	result := sessionRun{Records: map[string]any{}}
	for _, step := range sessionSteps() {
		resolved := step
		resolved.args = make([]string, len(step.args))
		for i, arg := range step.args {
			resolved.args[i] = strings.ReplaceAll(arg, anonymousID, anon)
		}
		got := run(state, self, log, resolved)
		if len(step.args) == 4 && step.args[1] == "start" && step.args[2] == "--grace" && len(got.JSON) == 1 {
			anon, _ = got.JSON[0]["session"].(string)
		}
		result.Steps = append(result.Steps, maskID(got, anon))
	}
	down, _ := os.ReadFile(log) // #nosec G304 -- test file
	if anon != "" {
		down = bytes.ReplaceAll(down, []byte(anon), []byte(anonymousID))
	}
	result.Down = string(down)
	for _, name := range []string{"lane1.json", "kept1.json", "fresh2.json"} {
		data, err := os.ReadFile(filepath.Join(state, "frostline", "sessions", name)) // #nosec G304 -- test file
		if err != nil {
			result.Records[name] = nil
			continue
		}
		var record map[string]any
		if json.Unmarshal(data, &record) != nil {
			t.Fatalf("%s: unreadable record %s", name, data)
		}
		result.Records[name] = volatile(record)
	}
	return result
}

// sessionGolden is what the Python session/use workflow did for sessionSteps, recorded before it was deleted
// (FROSTLINE_RECORD_SESSION_GOLDEN=1 with FROSTLINE_SESSION_ORACLE_STACK naming a canon/stack that still has it).
const sessionGolden = "testdata/python-session.json"

// TestSessionPythonParity drives the Go front through the same steps the Python workflow was recorded on and
// compares exit codes, JSON, human text, stderr, the records and what teardown ran.
func TestSessionPythonParity(t *testing.T) {
	var want sessionRun
	if os.Getenv("FROSTLINE_RECORD_SESSION_GOLDEN") == "1" {
		if os.Getenv("FROSTLINE_SESSION_ORACLE_STACK") == "" {
			t.Fatal("recording needs FROSTLINE_SESSION_ORACLE_STACK: a canon/stack that still has the Python session workflow")
		}
		want = runSteps(t, func(state, self, log string, step sessionStep) observed {
			return runPythonSession(t, state, self, log, step)
		})
		data, err := json.MarshalIndent(want, "", " ")
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(sessionGolden, append(data, '\n'), 0o600); err != nil {
			t.Fatal(err)
		}
	} else {
		data, err := os.ReadFile(sessionGolden)
		if err != nil {
			t.Fatal(err)
		}
		if err := json.Unmarshal(data, &want); err != nil {
			t.Fatal(err)
		}
	}
	got := runSteps(t, func(state, self, log string, step sessionStep) observed {
		return runGoSession(t, state, self, log, step)
	})
	steps := sessionSteps()
	if len(got.Steps) != len(want.Steps) {
		t.Fatalf("%d steps, golden %d", len(got.Steps), len(want.Steps))
	}
	for i, step := range steps {
		g, w := got.Steps[i], want.Steps[i]
		if g.Code != w.Code {
			t.Errorf("%v: exit %d, Python %d (stderr %q / %q)", step.args, g.Code, w.Code, g.Stderr, w.Stderr)
		}
		if !reflect.DeepEqual(g.JSON, w.JSON) {
			t.Errorf("%v: JSON\n go: %v\n py: %v", step.args, g.JSON, w.JSON)
		}
		if step.human && g.Stdout != w.Stdout {
			t.Errorf("%v: human text\n go: %q\n py: %q", step.args, g.Stdout, w.Stdout)
		}
		if g.Stderr != w.Stderr {
			t.Errorf("%v: stderr\n go: %q\n py: %q", step.args, g.Stderr, w.Stderr)
		}
	}
	if got.Down != want.Down || !strings.Contains(got.Down, `"data", "clear"`) || !strings.Contains(got.Down, `"down"`) {
		t.Errorf("teardown calls differ:\n go: %s\n py: %s", got.Down, want.Down)
	}
	if !reflect.DeepEqual(got.Records, want.Records) {
		t.Errorf("records differ:\n go: %v\n py: %v", got.Records, want.Records)
	}
}

func TestSessionEndKeepsTheRecordWhenDownFails(t *testing.T) {
	state := t.TempDir()
	self, log := writeFakeDown(t)
	runGoSession(t, state, self, log, sessionStep{args: []string{"session", "start", "--name", "s1"}})
	t.Setenv("FAKE_DOWN_EXIT", "1")
	t.Setenv("FAKE_DOWN_ANSWER", `{"ok": false, "error": "busy", "message": "device is busy"}`)
	got := runGoSession(t, state, self, log, sessionStep{args: []string{"session", "end", "s1"}})
	if got.Code != 1 || len(got.JSON) != 1 || got.JSON[0]["error"] != "busy" {
		t.Fatalf("down failure: %+v", got)
	}
	if _, err := os.Stat(filepath.Join(state, "frostline", "sessions", "s1.json")); err != nil {
		t.Fatalf("record removed after a failed down: %v", err)
	}
	t.Setenv("FAKE_DOWN_ANSWER", `{"ok": false, "error": "no-session"}`)
	if got := runGoSession(t, state, self, log, sessionStep{args: []string{"session", "end", "s1"}}); got.Code != 0 {
		t.Fatalf("no-session down counts as down: %+v", got)
	}
}

func TestSessionAndUseRefuseRootAndTheServiceAccount(t *testing.T) {
	for _, c := range []struct {
		message string
		uid     int
		service bool
	}{
		{"run this workflow as your own account without sudo", 0, false},
		{"run this workflow from your own account", 1000, true},
	} {
		for _, verb := range []string{"session", "use"} {
			var stdout, stderr bytes.Buffer
			state := t.TempDir()
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(key string) string {
				if key == "XDG_STATE_HOME" {
					return state
				}
				return ""
			}, lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return false },
				uid: func() int { return c.uid }, isService: func() bool { return c.service },
				exec:   func(string, []string, []string) int { return 0 },
				legacy: func(string, []string) int { t.Error("legacy route"); return 125 }}
			// The service account normally leaves through routeCaller before; call the session route directly.
			code, handled := app.routeAgentSession(t.Context(), []string{verb, "start"}, true)
			if !handled || code != 2 || !strings.Contains(stdout.String(), c.message) {
				t.Fatalf("%s as uid %d service %t: %d %s", verb, c.uid, c.service, code, stdout.String())
			}
			if entries, _ := os.ReadDir(state); len(entries) != 0 {
				t.Fatalf("%s wrote state as uid %d", verb, c.uid)
			}
		}
	}
}
