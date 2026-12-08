package main

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"syscall"
	"testing"
)

func TestResidentInitDeniesSameUIDProcRoot(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root may bypass proc-root restrictions with CAP_SYS_PTRACE")
	}
	const child = "FROSTLINE_TEST_RESIDENT_PROTECTED"
	if os.Getenv(child) == "1" { // the resident's init has run in this process too: stay up until stdin closes
		fmt.Println("ready")
		_, _ = io.Copy(io.Discard, os.Stdin)
		return
	}
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestResidentInitDeniesSameUIDProcRoot$")
	cmd.Stderr = os.Stderr
	cmd.Env = append(os.Environ(), child+"=1")
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		_ = stdin.Close()
		_ = cmd.Wait()
	}()
	if ready, err := bufio.NewReader(stdout).ReadString('\n'); err != nil || ready != "ready\n" {
		t.Fatalf("resident failed to initialize: %q %v", ready, err)
	}
	path := fmt.Sprintf("/proc/%d/root", cmd.Process.Pid)
	_, err = os.Readlink(path)
	if !errors.Is(err, syscall.EACCES) {
		t.Fatalf("same-UID peer could read resident root: %v", err)
	}
}
