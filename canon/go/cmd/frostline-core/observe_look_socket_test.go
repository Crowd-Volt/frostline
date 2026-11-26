package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/legacy"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/service"
)

// Canary 5af290ea9: on a sealed kit every native look failed as evidence-unavailable, because the resident control socket is
// published only for a launch with FROSTLINE_CTRL_SOCKET=1 and an ordinary install has none. The state below is shaped like
// that install: a ready session, a control-socket folder with only the headless test endpoints and no <hash>.sock for the
// device. look must be served by the legacy route, never fail as evidence-unavailable.
func TestLookWithoutAControlSocketIsServedByTheLegacyRoute(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name  string
		reply wire.ReplyMode
	}{{"text", wire.ReplyText}, {"typed", wire.ReplyTyped}} {
		t.Run(tc.name, func(t *testing.T) {
			state := t.TempDir()
			must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
			agent := filepath.Join(state, "frostline-agent")
			must(t, os.MkdirAll(agent, 0o700))
			doc, err := json.Marshal(map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
				"t_up": 5.0, "supervisor_pid": 7})
			must(t, err)
			must(t, os.WriteFile(filepath.Join(agent, "session.json"), doc, 0o600))
			sockets := filepath.Join(state, "control-socket")
			must(t, os.MkdirAll(sockets, 0o700))
			must(t, os.WriteFile(filepath.Join(sockets, "test-0123456789abcdef01234567.sock"), nil, 0o600))
			seen := filepath.Join(state, "wrapper-args")
			wrapper := filepath.Join(state, "wrapper")
			must(t, writeExec(wrapper, []byte("#!/bin/sh\necho \"$@\" > "+seen+"\necho '{\"ok\": true, \"cmd\": \"look\", \"legacy\": true}'\n"), 0o700)) //nolint:gosec // private test wrapper
			uid := uint32(os.Getuid())                                                                                                                    //nolint:gosec // a process uid is not negative
			bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
			handler := observationHandlers(state, bridge, uid)["look"]
			args, decodeErr := service.SchemaDecoder(catalog(), "look")(json.RawMessage(`{}`))
			must(t, decodeErr)
			var stdout, stderr bytes.Buffer
			call := &service.Call{Verb: "look", Args: args, Reply: tc.reply, Output: wire.OutputJSON, Stdout: &stdout, Stderr: &stderr,
				Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}, Deadline: time.Time{}}
			outcome := handler(t.Context(), call)
			if outcome.Err != nil || outcome.Code != 0 {
				t.Fatalf("outcome %+v, stdout %q, stderr %q", outcome, stdout.String(), stderr.String())
			}
			got := stdout.String() + string(outcome.Result)
			if !strings.Contains(got, `"legacy": true`) || strings.Contains(got, "evidence-unavailable") {
				t.Fatalf("reply %q is not the legacy look", got)
			}
			if tc.reply == wire.ReplyTyped && strings.TrimSpace(stdout.String()) != "" {
				t.Errorf("a typed reply printed %q", stdout.String())
			}
			args2, readErr := os.ReadFile(seen) //nolint:gosec // private test file
			if readErr != nil || !strings.Contains(string(args2), "look") {
				t.Errorf("the legacy wrapper got %q (%v)", args2, readErr)
			}
		})
	}
}

// Canary 5.38 (4.38 candidate, check 5): the first fix was tested against a stub wrapper, so it never met the Python CLI, which
// refused a direct look ("direct look runs through the Go core") while the core sent look to it: the two pointed at each other.
// This runs the real legacy adapter and the real Python CLI on the same no-socket state shape and expects a look result. The
// public route keeps its refusal: the same CLI run without the core's marker still says usage.
func TestLookWithoutAControlSocketRunsTheRealPythonCLI(t *testing.T) {
	t.Parallel()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	must(t, err)
	home := filepath.Dir(tools)
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	agent := filepath.Join(state, "frostline-agent")
	must(t, os.MkdirAll(agent, 0o700))
	frames := filepath.Join(state, "frames")
	must(t, os.MkdirAll(frames, 0o700))
	// The Python CLI treats a supervisor it did not see start as alive inside its grace window: this process stands in for it.
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	must(t, err)
	doc, err := json.Marshal(map[string]any{"id": "s1", "boot_id": strings.TrimSpace(string(boot)), "state": "ready", "frames": frames, "run": state, "app_run": state,
		"t_up": float64(time.Now().Unix()), "supervisor_pid": os.Getpid(), "supervisor_t": float64(time.Now().Unix())})
	must(t, err)
	must(t, os.WriteFile(filepath.Join(agent, "session.json"), doc, 0o600))
	wrapper := filepath.Join(state, "wrapper")
	script := "#!/bin/sh\nexec " + python + " -B " + filepath.Join(tools, "frostline.py") + " \"$@\"\n"
	must(t, writeExec(wrapper, []byte(script), 0o700)) //nolint:gosec // private test wrapper
	uid := uint32(os.Getuid())                         //nolint:gosec // a process uid is not negative
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Home: home, Wrapper: wrapper,
		SvcName: "frostline", SvcHome: state, RuntimeDir: state}}
	handler := observationHandlers(state, bridge, uid)["look"]
	args, decodeErr := service.SchemaDecoder(catalog(), "look")(json.RawMessage(`{"labels":0}`))
	must(t, decodeErr)
	var stdout, stderr bytes.Buffer
	call := &service.Call{Verb: "look", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &stdout, Stderr: &stderr,
		Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}}
	outcome := handler(t.Context(), call)
	got := stdout.String()
	if outcome.Err != nil || outcome.Code != 0 || !strings.Contains(got, `"cmd": "look"`) && !strings.Contains(got, `"cmd":"look"`) ||
		strings.Contains(got, "direct look runs through the Go core") || strings.Contains(got, `"error"`) {
		t.Fatalf("outcome %+v, stdout %q, stderr %q: the legacy look must return a look result", outcome, got, stderr.String())
	}
	// A real direct call, and a caller that sets the marker itself, still get the refusal.
	for _, env := range [][]string{nil, {"FROSTLINE_CORE_LOOK=1"}} {
		cmd := exec.CommandContext(t.Context(), wrapper, "--json", "look", "--labels", "0") //nolint:gosec // private test wrapper
		cmd.Env = append([]string{"FROSTLINE_HOME=" + home, "FROSTLINE_STATE=" + state, "PATH=" + os.Getenv("PATH")}, env...)
		raw, _ := cmd.CombinedOutput()
		if !strings.Contains(string(raw), "direct look runs through the Go core") {
			t.Errorf("a direct look (%v) got %q, want the usage refusal", env, raw)
		}
	}
}

// A control socket that is there but is not the resident's (wrong kind of file) is an untrusted endpoint: a real failure, never a
// reason to take the other route.
func TestLookWithAnUntrustedControlSocketStaysAFailure(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	agent := filepath.Join(state, "frostline-agent")
	must(t, os.MkdirAll(agent, 0o700))
	doc, err := json.Marshal(map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
		"t_up": 5.0, "supervisor_pid": 7})
	must(t, err)
	must(t, os.WriteFile(filepath.Join(agent, "session.json"), doc, 0o600))
	sockets := filepath.Join(state, "control-socket")
	must(t, os.MkdirAll(sockets, 0o700))
	hash := sha256.Sum256([]byte(`["s1","b",5,7]`))
	must(t, os.WriteFile(filepath.Join(sockets, fmt.Sprintf("%x.sock", hash[:12])), nil, 0o600)) // a file, not a socket
	uid := uint32(os.Getuid())                                                                   //nolint:gosec // a process uid is not negative
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: "/bin/true"}}
	args, decodeErr := service.SchemaDecoder(catalog(), "look")(json.RawMessage(`{}`))
	must(t, decodeErr)
	call := &service.Call{Verb: "look", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{},
		Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}}
	outcome := observationHandlers(state, bridge, uid)["look"](t.Context(), call)
	if outcome.Err == nil || outcome.Err.Code != wire.CodeEvidenceUnavailable || outcome.Code != 21 {
		t.Fatalf("outcome %+v: an untrusted socket must fail as evidence-unavailable", outcome)
	}
}
