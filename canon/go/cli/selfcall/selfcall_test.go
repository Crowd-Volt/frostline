package selfcall

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/api/mcp"
)

func TestInvokerHoldsItsDeadlineAgainstAStuckGrandchild(t *testing.T) {
	dir := t.TempDir()
	stuck := filepath.Join(dir, "frostline")
	err := os.WriteFile(stuck, []byte("#!/bin/sh\nsleep 30 &\nsleep 30\n"), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	_, _, err = Invoker{Path: stuck, Timeout: 300 * time.Millisecond}.Invoke(t.Context(), []string{"run"}, nil)
	if !errors.Is(err, mcp.ErrInvokeTimeout) || time.Since(started) > 5*time.Second {
		t.Fatalf("invoke returned %v after %v", err, time.Since(started))
	}
}

func TestInvokerAnswersStdoutAndExitCode(t *testing.T) {
	dir := t.TempDir()
	front := filepath.Join(dir, "frostline")
	err := os.WriteFile(front, []byte("#!/bin/sh\nprintf '%s|%s|' \"$*\" \"$MARK\"\ncat\nexit 3\n"), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	out, code, err := Invoker{Path: front, Env: []string{"MARK=m1"}, Timeout: time.Minute}.Invoke(t.Context(), []string{"--json", "look"}, []byte("in"))
	if err != nil || code != 3 || string(out) != "--json look|m1|in" {
		t.Fatalf("invoke = %q %d %v", out, code, err)
	}
}

func TestACallSaysWhatItsContextSays(t *testing.T) {
	front := filepath.Join(t.TempDir(), "frostline")
	err := os.WriteFile(front, []byte("#!/bin/sh\necho \"mark=$MARK\"\n"), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	for want, ctx := range map[string]context.Context{"mark=": t.Context(), "mark=m1": context.WithoutCancel(WithEnv(t.Context(), "MARK=m1"))} {
		if code, last := Run(ctx, &Call{Progress: io.Discard, Executable: front, Args: []string{"up"}, Timeout: time.Minute}); code != 0 || string(last) != want {
			t.Errorf("%d %q, want %q", code, last, want)
		}
	}
}
