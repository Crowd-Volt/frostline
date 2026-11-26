package main

import (
	"bytes"
	"os"
	"os/exec"
	"syscall"
	"testing"
)

const ownProcessEnv = "FROSTLINE_TEST_OWN_PROCESS"

// inOwnProcess is for a test that other tests in this process would disturb: it reads a process-wide counter (goroutines,
// allocations), or it needs a flock to be free the moment it is released, which a child forked by another test delays
// until its exec. The test runs alone in a child copy of this test binary (the same race-detector build), so the parent
// can run it in parallel with the others. True in the parent, which has the child's verdict and must return; false in the
// child, which runs the test. env is added to the child's environment.
func inOwnProcess(t *testing.T, env ...string) bool {
	t.Helper()
	if os.Getenv(ownProcessEnv) == t.Name() {
		return false
	}
	t.Parallel()
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^"+t.Name()+"$", "-test.count=1", "-test.v", "-test.timeout=8m") //nolint:gosec // the test binary itself
	cmd.Env = append(append(os.Environ(), ownProcessEnv+"="+t.Name()), env...)
	out, err := cmd.CombinedOutput()
	t.Logf("in its own process:\n%s", out)
	// The PASS line too: a child that matched no test, or skipped it, also exits 0.
	if err != nil || !bytes.Contains(out, []byte("--- PASS: "+t.Name()+" (")) {
		t.Fatalf("the test did not pass in its own process: %v", err)
	}
	return true
}

// writeExec is os.WriteFile for a file that a test then runs. Tests run in parallel and start processes: a child forked
// while the file is open for writing holds that descriptor until its exec, and running the file meanwhile fails with
// "text file busy" (golang/go#22315). Holding the fork lock keeps every fork out until the file is closed.
func writeExec(path string, data []byte, mode os.FileMode) error {
	syscall.ForkLock.RLock()
	defer syscall.ForkLock.RUnlock()
	return os.WriteFile(path, data, mode) //nolint:wrapcheck // the caller reports it as os.WriteFile's
}
