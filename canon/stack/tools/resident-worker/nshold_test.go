package main

import (
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The holder is execed through a descriptor with argv[0] frostline-ns-holder (frostline_nsd.py start_holder). It must stay
// up under that name, idle, and end on the default action of SIGTERM, as the sleep it replaced did.
func TestNsHoldStaysUpUntilTerm(t *testing.T) {
	bin := os.Getenv("FROSTLINE_TEST_RESIDENT_BIN")
	if bin == "" {
		bin = t.TempDir() + "/frostline-resident"
		build := exec.Command("go", "build", "-mod=vendor", "-o", bin, ".")
		build.Env = append(os.Environ(), "CGO_ENABLED=0")
		if out, err := build.CombinedOutput(); err != nil {
			t.Fatalf("build: %v: %s", err, out)
		}
	}
	f, err := os.Open(bin)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	cmd := exec.Command("/proc/self/fd/3", "ns-hold")
	cmd.Args[0] = "frostline-ns-holder"
	cmd.ExtraFiles = []*os.File{f}
	cmd.Env = []string{}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		t.Fatalf("the holder ended on its own: %v", err)
	case <-time.After(300 * time.Millisecond):
	}
	line, err := os.ReadFile("/proc/" + strconv.Itoa(cmd.Process.Pid) + "/cmdline")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(string(line), "frostline-ns-holder\x00") {
		t.Fatalf("cmdline %q does not start with frostline-ns-holder", line)
	}
	if err := cmd.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		ws, ok := cmd.ProcessState.Sys().(syscall.WaitStatus)
		if !ok || !ws.Signaled() || ws.Signal() != syscall.SIGTERM {
			t.Fatalf("the holder did not end by SIGTERM: %v", err)
		}
	case <-time.After(5 * time.Second):
		_ = cmd.Process.Kill()
		t.Fatal("the holder outlived SIGTERM")
	}
}

func TestNsHoldRefusesArguments(t *testing.T) {
	if got := nsHoldMain([]string{"infinity"}); got != 2 {
		t.Fatalf("ns-hold with an argument returned %d, want 2 (usage)", got)
	}
}
