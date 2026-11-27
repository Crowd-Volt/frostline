//go:build linux

package serve

import (
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/cli/session"
)

// sleeper starts script under sh with mark in its environment ("" for none) and returns the shell and what it prints
// first, the pid of a child it started.
func sleeper(t *testing.T, shell, mark, script string) (*exec.Cmd, int) {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), shell, "-c", script) // #nosec G204 -- the test's own script
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	if mark != "" {
		cmd.Env = append(cmd.Env, session.PipeEnv+"="+mark)
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		_ = cmd.Wait()
	})
	var line []byte
	for one := make([]byte, 1); !strings.HasSuffix(string(line), "\n"); {
		if _, err = io.ReadFull(out, one); err != nil {
			t.Fatal(err)
		}
		line = append(line, one[0])
	}
	child, err := strconv.Atoi(strings.TrimSpace(string(line)))
	if err != nil {
		t.Fatal(err)
	}
	return cmd, child
}

func runs(pid int) bool {
	_, ok := readProc(pid) // a zombie is not running
	return ok
}

// stops reports whether pid stops running within a few seconds.
func stops(pid int) bool {
	for deadline := time.Now().Add(3 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if !runs(pid) {
			return true
		}
	}
	return false
}

const withChild = "sleep 60 & echo $!; wait"

// A new broker ends what a crashed one left: the unit's processes that carry a pipe's id, and their children, also one
// that dropped the id. A session keeper stays, and so does anything outside the unit (REVIEW-1722 S4).
func TestReapLeftoversEndsACrashedBrokersSessions(t *testing.T) {
	front, child := sleeper(t, "/bin/sh", "left-"+t.Name(), "env -i /bin/sleep 60 & echo $!; wait")
	keeper, keeperChild := sleeper(t, "/bin/sh", session.PipeKeeper, withChild)
	outside, outsideChild := sleeper(t, "/bin/sh", "outside-"+t.Name(), withChild)
	unit := map[int]bool{front.Process.Pid: true, keeper.Process.Pid: true, keeperChild: true}
	if left := reapLeftovers(func(pid int) bool { return unit[pid] }, time.Second); left != 0 {
		t.Fatalf("%d processes outlived SIGKILL", left)
	}
	for what, pid := range map[string]int{"the leftover front": front.Process.Pid, "its child without the mark": child} {
		if !stops(pid) {
			t.Errorf("%s still runs", what)
		}
	}
	for what, pid := range map[string]int{"the keeper": keeper.Process.Pid, "the keeper's child": keeperChild, "a process outside the unit": outside.Process.Pid, "its child": outsideChild} {
		if !runs(pid) {
			t.Errorf("%s was ended", what)
		}
	}
}

// EndAccount ends the processes whose executable is a front, and their children, and nothing else of the account's.
func TestEndAccountEndsOnlyTheFrontsAndTheirChildren(t *testing.T) {
	shell, err := os.ReadFile("/bin/sh")
	if err != nil {
		t.Fatal(err)
	}
	front := filepath.Join(t.TempDir(), "front")
	if err = os.WriteFile(front, shell, 0o700); err != nil { //nolint:gosec // G306: the test runs it
		t.Fatal(err)
	}
	keeper, child := sleeper(t, front, session.PipeKeeper, withChild)
	other, otherChild := sleeper(t, "/bin/sh", "", withChild)
	if left := EndAccount(os.Getuid(), func(exe string) bool { return exe == front }, time.Second); left != 0 {
		t.Fatalf("%d processes outlived SIGKILL", left)
	}
	if !stops(keeper.Process.Pid) || !stops(child) {
		t.Error("the account's front or its child still runs")
	}
	if !runs(other.Process.Pid) || !runs(otherChild) {
		t.Error("another process of the account was ended")
	}
	if left := EndAccount(os.Getuid()+1, func(string) bool { return true }, time.Second); left != 0 || !runs(other.Process.Pid) {
		t.Error("another account's sweep ended this one's processes")
	}
}
