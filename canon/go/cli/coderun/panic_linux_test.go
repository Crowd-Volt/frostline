//go:build linux

package coderun

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"frostline/codemode/run"
)

// SEC-3192 F3: a run is this process's, `frostline mcp`'s for an execute, so a panic of the broker or of an inner call fails
// that run with an internal error, and the process, the run's device lock and the next run live on. A script's own calls are
// recovered inside the run (its lock released, its teardown run); a flow check's, here at the run's boundary.
func TestAPanicFailsTheRunNotTheProcess(t *testing.T) {
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	panicking := func(context.Context, []string, []string, []byte, io.Writer) int { panic("boom in an inner call") }
	runner := NewRunner(t.TempDir(), "/bin/true", panicking, []string{"USER=alice"}, 1000, false)
	defer runner.Close()
	invoker := Invoker{Runner: runner, Else: &otherInvoker{}}
	for _, words := range [][]string{{"--lang", "js"}, {"--lang", "flow"}} {
		script := "return d.all(() => 2)" // the type check asks the device list first: the inner call panics
		if words[1] == "flow" {
			script = "appId: a.b\n---\n- launchApp\n"
		}
		argv := append([]string{"--json", "--device", "sim-9", "run", "-"}, words...)
		out, code, err := invoker.Invoke(t.Context(), argv, []byte(script))
		var result struct {
			Cmd, Error, Message string
			OK                  bool
		}
		if err != nil || json.Unmarshal(out, &result) != nil || result.Cmd != "run" {
			t.Fatalf("%v: %q %d %v", words, out, code, err)
		}
		if result.Error == "disabled" {
			t.Skip("Code Mode is disabled on this host")
		}
		if result.OK || code != 1 || result.Error != "internal" || !strings.Contains(result.Message, "boom in an inner call") {
			t.Fatalf("%v: %d %q", words, code, out)
		}
	}
	lock, err := os.OpenFile(filepath.Join(state, "frostline", "run-dev-"+run.DeviceKey("sim-9")+".lock"), os.O_WRONLY, 0) //nolint:gosec // the test's own state
	if err != nil {
		t.Fatalf("the script's run took no lock: %v", err)
	}
	defer func() { _ = lock.Close() }()
	if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatalf("the failed run kept its device lock: %v", err)
	}
}
