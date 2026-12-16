//go:build linux

package coderun

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/run"
)

// innerCall is one call a run made through its front.
type innerCall struct {
	argv, environ []string
}

// recordingFront answers `device list` with one device and keeps every inner call.
type recordingFront struct {
	calls []innerCall
	mu    sync.Mutex
}

func (f *recordingFront) front(_ context.Context, argv, environ []string, _ []byte, stdout io.Writer) int {
	f.mu.Lock()
	f.calls = append(f.calls, innerCall{argv: slices.Clone(argv), environ: slices.Clone(environ)})
	f.mu.Unlock()
	_, _ = io.WriteString(stdout, `{"ok":true,"devices":[{"device":"sim-9"}]}`+"\n")
	return 0
}

// An execute's run is this process's: the script and device reach it, and its inner calls go to the front in this process with
// the runner's environment (the MCP session's id and child marker), the run's id and JSON output.
func TestInvokerRunsInThisProcessWithTheRunnersEnvironment(t *testing.T) {
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	recorded := &recordingFront{}
	// fl.each's lent lock and call share are the run's own: no inner call gets them
	environ := []string{"FROSTLINE_SESSION=agent2", "FROSTLINE_MCP_CHILD=1", "USER=alice", "FROSTLINE_RUN_LENT_LOCK=nonce", "FROSTLINE_RUN_MAX_CALLS=50"}
	runner := NewRunner(t.TempDir(), "/bin/true", recorded.front, environ, 1000, false)
	defer runner.Close()
	invoker := Invoker{Runner: runner, Else: &otherInvoker{}}
	out, code, err := invoker.Invoke(t.Context(), []string{"--json", "--device", "sim-9", "run", "-", "--lang", "js"}, []byte("return d.all(() => 2)"))
	if err != nil || code == 0 {
		t.Fatalf("run without a worker = %q %d %v", out, code, err)
	}
	var result struct {
		Cmd   string `json:"cmd"`
		Error string `json:"error"`
	}
	if json.Unmarshal(out, &result) != nil || result.Cmd != "run" {
		t.Fatalf("result %q", out)
	}
	if result.Error == "disabled" {
		t.Skip("Code Mode is disabled on this host")
	}
	if _, statErr := os.Stat(filepath.Join(state, "frostline", "run-dev-"+run.DeviceKey("sim-9")+".lock")); statErr != nil {
		t.Fatalf("the run took no lock for sim-9: %v", statErr)
	}
	recorded.mu.Lock()
	calls := slices.Clone(recorded.calls)
	recorded.mu.Unlock()
	if len(calls) != 1 || !slices.Equal(calls[0].argv, []string{"_dispatch", "--", "--json", "device", "list"}) {
		t.Fatalf("inner calls %+v, want the device list the script's d.all asks", calls)
	}
	lookup := LookupIn(calls[0].environ)
	for key, want := range map[string]string{"FROSTLINE_SESSION": "agent2", "FROSTLINE_MCP_CHILD": "1", "FROSTLINE_OUTPUT": "json",
		"FROSTLINE_CALLER": "alice"} {
		if got, _ := lookup(key); got != want {
			t.Errorf("inner call %s = %q, want %q (%q)", key, got, want, calls[0].environ)
		}
	}
	for _, key := range []string{"FROSTLINE_RUN_LENT_LOCK", "FROSTLINE_RUN_MAX_CALLS"} {
		if value, given := lookup(key); given {
			t.Errorf("inner call %s = %q", key, value)
		}
	}
	if checker := withoutKeys(environ, runOnly()); len(checker) != 3 || slices.ContainsFunc(checker, func(entry string) bool {
		return strings.HasPrefix(entry, "FROSTLINE_RUN_")
	}) {
		t.Errorf("the type check's front starts with %q", checker)
	}
	if id, _ := lookup("FROSTLINE_RUN_ID"); !strings.HasPrefix(id, "r-") {
		t.Errorf("inner call FROSTLINE_RUN_ID = %q", id)
	}
	// a script that names no device asks nothing before its first call
	recorded.calls = nil
	if _, _, err = invoker.Invoke(t.Context(), []string{"--json", "--device", "sim-9", "run", "-"}, []byte("return 2")); err != nil || len(recorded.calls) != 0 {
		t.Fatalf("plain script made calls %+v (%v)", recorded.calls, err)
	}
}
