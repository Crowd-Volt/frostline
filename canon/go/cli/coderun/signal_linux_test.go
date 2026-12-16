//go:build linux

package coderun

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/codemode/run"
	"frostline/codemode/typecheck"
)

// SEC-3192 F4: `frostline run` from a shell ends its run's context on SIGINT, SIGTERM and SIGHUP, so the run tears down (an open
// take stopped, fl.each's lends ended) instead of the process dying at once, as frostline_run.run_script's handlers did. The run's
// type check, which reads the run's context, sends the signal to this process and waits for that context to end.
func TestAShellRunEndsItsContextOnASignal(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	runner := NewRunner(t.TempDir(), "/bin/true", (&recordingFront{}).front, []string{"USER=alice"}, 1000, false)
	defer runner.Close()
	for _, sig := range []syscall.Signal{syscall.SIGTERM, syscall.SIGHUP, syscall.SIGINT} {
		ended := make(chan bool, 1)
		runner.checked = run.NewChecked(func(ctx context.Context, _ *typecheck.Request) ([]byte, error) {
			if err := syscall.Kill(os.Getpid(), sig); err != nil {
				return nil, err
			}
			select {
			case <-ctx.Done():
				ended <- true
			case <-time.After(10 * time.Second):
				ended <- false
			}
			return []byte(`{"reply": {}}`), nil
		})
		var out bytes.Buffer
		runner.Shell(t.Context(), &Call{Stdin: strings.NewReader("return 1"), Stdout: &out, Stderr: io.Discard, Words: []string{"-"}, JSON: true}, "sim-9")
		var result struct{ Error, Message string }
		if json.Unmarshal(out.Bytes(), &result) == nil && result.Error == "disabled" {
			t.Skip("Code Mode is disabled on this host")
		}
		if want := fmt.Sprintf("the run was cancelled by signal %d", int(sig)); result.Error != "cancelled" || result.Message != want {
			t.Errorf("%v: %s, want cancelled: %s", sig, out.String(), want)
		}
		select {
		case stopped := <-ended:
			if !stopped {
				t.Fatalf("%v did not end the run's context: %s", sig, out.String())
			}
		default:
			t.Fatalf("the run never reached its check: %s", out.String())
		}
	}
}
