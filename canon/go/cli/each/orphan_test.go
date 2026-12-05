package each

import (
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The test binary plays two parts for TestAKilledParentRunEndsItsFanOut: `_each` itself (its parent is a shell the test
// SIGKILLs, as the core does to a run it ends outright), and the child run `_each` starts (it says its pid, then drives on).
const (
	orphanEach  = "FL_TEST_EACH_ORPHAN"
	orphanChild = "FL_TEST_EACH_CHILD_PID"
	cliFront    = "FL_TEST_EACH_CLI"
	childDir    = "FL_TEST_EACH_CHILD_DIR"
)

func TestMain(m *testing.M) {
	switch {
	case os.Getenv(orphanEach) != "":
		_ = os.Unsetenv(orphanEach)
		request := `{"devices":["a"],"source":"d => 1","args":"null","timeout":null,"lent":[],"nonce":"","timeout_s":60,"calls_each":5}`
		code, _ := Front(context.Background(), []string{Command}, strings.NewReader(request), io.Discard, false, os.Getenv)
		os.Exit(code)
	case os.Getenv(cliFront) != "": // `frostline run f.js --device a --device b`, the front the test SIGTERMs
		_ = os.Unsetenv(cliFront)
		code, _ := Front(context.Background(), []string{"run", "f.js", "--device", "a", "--device", "b"}, strings.NewReader(""), io.Discard, false, os.Getenv)
		os.Exit(code)
	case os.Getenv(childDir) != "":
		_ = os.WriteFile(filepath.Join(os.Getenv(childDir), strconv.Itoa(os.Getpid())), nil, 0o600)
		time.Sleep(time.Minute)
		os.Exit(0)
	case os.Getenv(orphanChild) != "":
		_ = os.WriteFile(os.Getenv(orphanChild), []byte(strconv.Itoa(os.Getpid())), 0o600)
		time.Sleep(time.Minute)
		os.Exit(0)
	}
	os.Exit(m.Run())
}

// A parent run killed outright runs no cleanup: `_each` sees its parent go and kills its child runs (REVIEW-2110 F2b).
func TestAKilledParentRunEndsItsFanOut(t *testing.T) {
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	pidFile := filepath.Join(t.TempDir(), "child.pid")
	parent := exec.CommandContext(t.Context(), "/bin/sh", "-c", `"$0" & wait`, self) // #nosec G204 -- the test binary itself
	parent.Env = append(os.Environ(), orphanEach+"=1", orphanChild+"="+pidFile)
	if err = parent.Start(); err != nil {
		t.Fatal(err)
	}
	child := 0
	for deadline := time.Now().Add(20 * time.Second); child == 0 && time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if text, readErr := os.ReadFile(pidFile); /* #nosec G304 -- the test's own temp file */ readErr == nil && len(text) > 0 {
			child, _ = strconv.Atoi(string(text))
		}
	}
	if child == 0 {
		_ = parent.Process.Kill()
		t.Fatal("the child run never started")
	}
	t.Cleanup(func() { _ = syscall.Kill(child, syscall.SIGKILL) })
	_ = parent.Process.Kill()
	_ = parent.Wait()
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if ended(child) {
			return
		}
	}
	t.Errorf("child run %d still runs 5 s after its parent run was killed", child)
}

// ended says PID has exited: gone, or a zombie its new parent has not reaped yet.
func ended(pid int) bool {
	stat, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return errors.Is(err, os.ErrNotExist)
	}
	text := string(stat)
	fields := strings.Fields(text[strings.LastIndexByte(text, ')')+1:])
	return len(fields) > 0 && fields[0] == "Z"
}

// whileParent ends its context when the parent exits, and not before.
func TestWhileParentEndsWhenTheParentIsGone(t *testing.T) {
	t.Parallel()
	exited := make(chan struct{})
	ctx, cancel := whileParent(t.Context(), exited)
	defer cancel()
	select {
	case <-ctx.Done():
		t.Fatal("ended while the parent was there")
	case <-time.After(30 * time.Millisecond):
	}
	close(exited)
	select {
	case <-ctx.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("still running after the parent left")
	}
}

// SIGTERM (or Ctrl-C, or a closed terminal) to `frostline run FILE --device a --device b` ends its child runs with it.
func TestASignalledCLIFanOutEndsItsChildRuns(t *testing.T) {
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	front := exec.CommandContext(t.Context(), self) // #nosec G204 -- the test binary itself
	front.Env = append(os.Environ(), cliFront+"=1", childDir+"="+dir)
	if err = front.Start(); err != nil {
		t.Fatal(err)
	}
	var children []int
	for deadline := time.Now().Add(20 * time.Second); len(children) < 2 && time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		children = children[:0]
		entries, _ := os.ReadDir(dir)
		for _, entry := range entries {
			if pid, convErr := strconv.Atoi(entry.Name()); convErr == nil {
				children = append(children, pid)
			}
		}
	}
	for _, pid := range children {
		t.Cleanup(func() { _ = syscall.Kill(pid, syscall.SIGKILL) })
	}
	if len(children) < 2 {
		_ = front.Process.Kill()
		t.Fatalf("children started: %v", children)
	}
	t.Cleanup(func() { _ = front.Process.Kill(); _ = front.Wait() })
	_ = front.Process.Signal(syscall.SIGTERM)
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if ended(children[0]) && ended(children[1]) {
			return
		}
	}
	t.Errorf("child runs %v still run 5 s after their front got SIGTERM", children)
}
