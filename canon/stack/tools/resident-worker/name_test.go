package main

import (
	"os"
	"os/exec"
	"strings"
	"testing"
)

// Every park execs the worker through a descriptor, which names the process after the descriptor's number. The name must
// be on the process (its first thread) by the time main starts: init is the only place Go guarantees that thread.
func TestTheProcessIsNamedBeforeMain(t *testing.T) {
	const child = "FROSTLINE_TEST_RESIDENT_NAME"
	if os.Getenv(child) == "1" {
		comm, err := os.ReadFile("/proc/self/comm")
		if err != nil {
			t.Fatal(err)
		}
		_, _ = os.Stdout.WriteString("comm=" + strings.TrimSpace(string(comm)) + "\n")
		return
	}
	self, err := os.Open("/proc/self/exe")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = self.Close() }()
	cmd := exec.Command("/proc/self/fd/3", "-test.run=^TestTheProcessIsNamedBeforeMain$")
	cmd.ExtraFiles = []*os.File{self}
	cmd.Env = append(os.Environ(), child+"=1")
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("%v: %s", err, out)
	}
	if want := "comm=frostline-resid\n"; !strings.Contains(string(out), want) {
		t.Fatalf("a worker execed through a descriptor printed %q, want %q", out, want)
	}
}
