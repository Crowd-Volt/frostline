package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// rnFakes put a fake front and a fake python3 in a directory: the front answers `forward ls` (the token's forward check) and
// logs every call; the python records its argv, its environment and a copy of the script it was given.
type rnFakes struct{ dir, front, python, frontLog, pythonLog, script, env string }

func newRNFakes(t *testing.T, r *rig) *rnFakes {
	t.Helper()
	dir := t.TempDir()
	f := &rnFakes{dir: dir, front: filepath.Join(dir, "front"), python: filepath.Join(dir, "python3"), frontLog: filepath.Join(dir, "front.log"),
		pythonLog: filepath.Join(dir, "python.log"), script: filepath.Join(dir, "script.copy"), env: filepath.Join(dir, "env.log")}
	frontScript := "#!/bin/sh\necho \"$*\" >> " + f.frontLog + "\n" +
		"if [ -e " + filepath.Join(dir, "noforward") + " ]; then echo '{\"ok\":false,\"error\":\"permission\",\"message\":\"forward requires forward permission\"}'; exit 2; fi\n" +
		"echo '{\"ok\":true}'\n"
	pythonScript := "#!/bin/sh\necho \"$*\" >> " + f.pythonLog + "\ncp \"$3\" " + f.script + "\nenv > " + f.env + "\n" +
		"[ -e " + filepath.Join(dir, "pythonfails") + " ] && exit 3\nexit 0\n"
	for path, body := range map[string]string{f.front: frontScript, f.python: pythonScript} {
		if err := os.WriteFile(path, []byte(body), 0o700); err != nil { //nolint:gosec // a fake program the test runs
			t.Fatal(err)
		}
	}
	r.app.executable, r.app.python = f.front, f.python
	return f
}

func (f *rnFakes) read(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path) // #nosec G304 -- the test's own log
	if err != nil {
		return ""
	}
	return string(data)
}

func TestRNCopyIsTheShippedExtension(t *testing.T) {
	shipped, err := os.ReadFile("../../../extensions/rn/frostline-rn")
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(shipped, rnScript) {
		t.Fatal("cmd/frostline/rnext/frostline-rn differs from extensions/rn/frostline-rn: copy the shipped file over it")
	}
}

// rn up through a context with the forward permission: this machine's python3 runs the shipped extension, which drives the
// box through this same front under the same context and device.
func TestRNUpRunsThroughAContextThatMayForward(t *testing.T) {
	t.Setenv("FROSTLINE_STRAY", "leak")
	r := newRig(t, "")
	r.save(t, "one", "d1")
	f := newRNFakes(t, r)
	if code := r.run(t, "--context", "one", "rn", "up", "MyApp", "--port", "8081", "--wait-for", "Home"); code != 0 {
		t.Fatalf("code %d, stderr %s", code, r.stderr)
	}
	if got := f.read(t, f.frontLog); got != "--context one --device d1 forward ls --json\n" {
		t.Fatalf("the permission check was %q", got)
	}
	line := strings.TrimSpace(f.read(t, f.pythonLog))
	if !strings.HasPrefix(line, "-I -B ") || !strings.HasSuffix(line, " up MyApp --port 8081 --wait-for Home") {
		t.Fatalf("python was run as %q", line)
	}
	if !bytes.Equal([]byte(f.read(t, f.script)), rnScript) {
		t.Fatal("python was given something other than the embedded extension")
	}
	env := f.read(t, f.env)
	for _, want := range []string{"FROSTLINE_BIN=" + f.front, "FROSTLINE_CONTEXT=one", "FROSTLINE_DEVICE=d1", "FROSTLINE_CONFIG=" + r.conf, "FROSTLINE_EXTENSION_CHILD=1"} {
		if !strings.Contains(env, want+"\n") {
			t.Errorf("the extension's environment lacks %s", want)
		}
	}
	if strings.Contains(env, "FROSTLINE_STRAY") {
		t.Error("an unrelated FROSTLINE_ variable reached the extension")
	}
	if _, err := os.Stat(strings.Fields(line)[2]); !os.IsNotExist(err) {
		t.Errorf("the script copy was left behind: %v", err)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("rn made a call of its own: %d remote, %d local", r.got.n, *r.local)
	}
}

// Without the forward permission the refusal is typed and comes before the extension starts: no Metro check, no forward, no
// lease, no launch.
func TestRNUpWithoutTheForwardPermissionIsRefusedBeforeAnything(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	f := newRNFakes(t, r)
	if err := os.WriteFile(filepath.Join(f.dir, "noforward"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	code := r.run(t, "--context", "one", "rn", "up", "MyApp", "--json")
	if code != 2 || !strings.Contains(r.stdout.String(), `"error":"permission"`) || !strings.Contains(r.stdout.String(), "forward requires forward permission") {
		t.Fatalf("code %d, stdout %s", code, r.stdout)
	}
	if got := f.read(t, f.pythonLog); got != "" {
		t.Fatalf("the extension ran: %q", got)
	}
	if got := f.read(t, f.frontLog); got != "--context one --device d1 forward ls --json\n" {
		t.Fatalf("the front was called as %q", got)
	}
}

// status and reload talk to the local session only: they need no forward permission and no box call.
func TestRNStatusNeedsNoForwardPermissionAndKeepsTheExitCode(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	f := newRNFakes(t, r)
	if err := os.WriteFile(filepath.Join(f.dir, "noforward"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(f.dir, "pythonfails"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if code := r.run(t, "--device", "d9", "rn", "status"); code != 3 {
		t.Fatalf("the extension's exit code was lost: %d", code)
	}
	if got := f.read(t, f.frontLog); got != "" {
		t.Fatalf("status called the box: %q", got)
	}
	if !strings.Contains(f.read(t, f.env), "FROSTLINE_DEVICE=d9\n") {
		t.Error("the device flag did not reach the extension")
	}
}

func TestRNRefusesAGatedOriginAndAMissingPython(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	f := newRNFakes(t, r)
	r.app.lookupEnv = func(k string) (string, bool) { return "1", k == "FROSTLINE_MCP_CHILD" }
	if code := r.run(t, "--context", "one", "rn", "up", "MyApp"); code != 2 || f.read(t, f.pythonLog) != "" || f.read(t, f.frontLog) != "" {
		t.Fatalf("a gated origin ran rn: %d", code)
	}
	r.app.lookupEnv = func(string) (string, bool) { return "", false }
	r.app.python = ""
	t.Setenv("PATH", f.dir+"/nowhere")
	if code := r.run(t, "--context", "one", "rn", "up", "MyApp"); code != 2 || !strings.Contains(r.stderr.String(), "needs python3") || f.read(t, f.frontLog) != "" {
		t.Fatalf("code %d, stderr %s", code, r.stderr)
	}
}
