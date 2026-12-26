package session

import (
	"bufio"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"testing"
)

// The same on real processes: an agent (a shell here, which the test names by the program it runs as) starts a server and a command, and
// the command is of the server's session; the test's own process, which started the agent, is not.
func TestShellOfRealProcesses(t *testing.T) {
	dir := t.TempDir()
	agent := dir + "/agent" // any program that is no shell by name
	shell, err := exec.LookPath("bash")
	if err != nil {
		t.Skip("no bash")
	}
	if err = os.Symlink(shell, agent); err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), agent, "-c", "sleep 60 < <(sleep 60) & echo $!; bash -c 'sleep 60 & echo $!; wait' & wait") //nolint:gosec // the test's own words
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	stay, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = stay.Close() }()
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	lines := bufio.NewScanner(out)
	var pids []int
	for len(pids) < 2 && lines.Scan() {
		pid, convErr := strconv.Atoi(strings.TrimSpace(lines.Text()))
		if convErr != nil {
			t.Fatal(convErr)
		}
		pids = append(pids, pid)
	}
	defer func() {
		for _, pid := range pids {
			if p, findErr := os.FindProcess(pid); findErr == nil {
				_ = p.Kill()
			}
		}
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
	}()
	if len(pids) != 2 {
		t.Fatal("the agent did not name its two processes")
	}
	store, err := Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return dir
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("real", StartOptions{Kind: KindMCP, PID: pids[0]}); err != nil {
		t.Fatal(err)
	}
	if got := store.ShellOf(pids[1]); got == nil || got.ID != "real" {
		t.Errorf("the agent's command is of session %v, want real", got)
	}
	if !store.Typed(pids[1]) {
		t.Error("a line that the agent's shell was given counts as a script")
	}
	if got := store.ShellOf(os.Getpid()); got != nil {
		t.Errorf("the process that started the agent is of session %s", got.ID)
	}
	if got := store.ShellOf(pids[0]); got != nil {
		t.Errorf("the server itself is a shell of session %s", got.ID)
	}
	var here string
	names := func(ns string) {
		if _, err := store.Update("real", func(r *Record) { here, r.PIDNS = r.PIDNS, ns }); err != nil {
			t.Fatal(err)
		}
	}
	names("pid:[1]")
	if got := store.ShellOf(pids[1]); got != nil {
		t.Errorf("a server with that number in another container: session %s", got.ID)
	}
	names(here)
	if err := store.MarkLeft("real", pids[0]); err != nil {
		t.Fatal(err)
	}
	if got := store.ShellOf(pids[1]); got != nil || store.Served() {
		t.Errorf("the connection ended and its process still runs: session %v, served %v", got, store.Served())
	}
}
