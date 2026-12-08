package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// writeIdentity is monitor.py's SS.write_identity for process pid: its pid and pidfs inode in dir/monitor.id.
func writeIdentity(t *testing.T, dir string, pid int, ino uint64) {
	t.Helper()
	b, _ := json.Marshal(map[string]any{"pid": pid, "ino": ino})
	if err := os.WriteFile(filepath.Join(dir, "monitor.id"), b, 0o600); err != nil {
		t.Fatal(err)
	}
}

func inodeOf(t *testing.T, pid int) uint64 {
	t.Helper()
	pfd, err := pidfdOpen(pid)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(pfd) }()
	ino, ok := pidfsInode(pfd)
	if !ok {
		t.Skip("this kernel's pidfds have no inode of their own")
	}
	return ino
}

// A stop signals the monitor the run folder names, by pidfd: no /proc listing (hidepid=invisible hides the monitor).
func TestAStopSignalsTheMonitorTheRunFolderNames(t *testing.T) {
	dir := t.TempDir()
	mon := exec.Command("sleep", "30")
	other := exec.Command("sleep", "30")
	for _, c := range []*exec.Cmd{mon, other} {
		if err := c.Start(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = c.Process.Kill(); _ = c.Wait() })
	}
	// a pid named with another task's inode (the pid was reused): nothing is sent
	writeIdentity(t, dir, mon.Process.Pid, inodeOf(t, other.Process.Pid))
	if signalMonitor(dir) {
		t.Fatal("a pid whose inode is not the recorded one was signalled")
	}
	writeIdentity(t, dir, mon.Process.Pid, inodeOf(t, mon.Process.Pid))
	if !signalMonitor(dir) {
		t.Fatal("the named monitor was not signalled")
	}
	done := make(chan error, 1)
	go func() { done <- mon.Wait() }()
	select {
	case err := <-done:
		if ws, ok := mon.ProcessState.Sys().(syscall.WaitStatus); !ok || ws.Signal() != syscall.SIGTERM {
			t.Fatalf("the monitor ended by %v, want SIGTERM", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the monitor did not end")
	}
	if other.ProcessState != nil {
		t.Fatal("another process was signalled")
	}
	if signalMonitor(t.TempDir()) || signalMonitor("") {
		t.Fatal("a folder without monitor.id signalled something")
	}
}
