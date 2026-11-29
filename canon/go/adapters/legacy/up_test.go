package legacy

import (
	"bytes"
	"strings"
	"testing"

	"frostline/ports"
)

// A launch's secret values reach the step on its private standard input, once, and nowhere a process listing, the step's
// environment or its parent's can show them (was the bridge's test of `up`, from before the verb moved into the core).
func TestLaunchSecretsReachTheStepOnPrivateStdinOnly(t *testing.T) {
	r := wrapper(t, `case "$*" in *never-log-me*) echo '{"error":"usage","message":"a secret in the arguments"}'; exit 3;; esac
env | grep -q never-log-me && { echo '{"error":"usage","message":"a secret in the environment"}'; exit 3; }
grep -aq never-log-me /proc/$$/cmdline /proc/$PPID/cmdline /proc/$$/environ /proc/$PPID/environ && { echo '{"error":"usage","message":"a secret in /proc"}'; exit 3; }
body=$(cat)
printf '{"launched":{"session":"s1","wait_s":1.5,"pid":7,"stdin":%s}}\n' "$body"`)
	started, err := (Launcher{CLI: r}).Launch(t.Context(), ports.StopTarget{Device: "a1"},
		&ports.LaunchIn{Argv: []string{"Demo", "--secrets", "-"}, Secrets: strings.NewReader(`{"fixture.password":"never-log-me\nsecond line"}` + "\n")})
	if err != nil {
		t.Fatalf("launch: %v", err)
	}
	if started.Session != "s1" || started.Pid != 7 || !strings.Contains(string(started.Carry), `never-log-me\nsecond line`) {
		t.Fatalf("launch answered %+v", started)
	}
}

// REVIEW-1787 B1: a launch step is the core's own child (it carries the marker), and a caller's own marker never reaches any
// process the core starts.
func TestLaunchStepsCarryTheCoresMarkerAndACallersNeverArrives(t *testing.T) {
	r := wrapper(t, `echo "{\"step\":\"${FROSTLINE_CORE_STEP:-none}\"}"`)
	out, err := r.CaptureStdin(t.Context(), []string{"_relaunch-step", "--argv", "[]"}, map[string]string{CoreStepEnv: "forged"}, "alice", strings.NewReader(""))
	if err != nil || strings.TrimSpace(string(out)) != `{"step":"1"}` {
		t.Fatalf("a step must carry the marker the core sets: %q, %v", out, err)
	}
	var plain bytes.Buffer
	if _, err := r.Run(t.Context(), &Request{Stdout: &plain, Env: map[string]string{CoreStepEnv: "1"}, Argv: []string{"look"}, Account: "alice", Output: "json"}); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(plain.String()) != `{"step":"none"}` {
		t.Fatalf("a caller's marker reached an ordinary call: %q", plain.String())
	}
}
