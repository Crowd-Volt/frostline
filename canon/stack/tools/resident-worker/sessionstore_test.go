package main

import (
	"path/filepath"
	"testing"
)

// While the core is down the worker goes on with the record it read last; one it never read is unavailable, not absent.
func TestSessionReadsHoldTheLastRecordWhileTheCoreIsDown(t *testing.T) {
	dir := t.TempDir()
	sock := filepath.Join(dir, "core.sock")
	d := &ctrlDevice{coreSocket: sock, sessionKey: "d1"}
	if _, err := d.readSession(); err == nil {
		t.Fatal("a core that never answered read as a record")
	}
	core := startFakeCore(t, sock)
	core.set(map[string]any{"id": "s", "state": "ready"})
	got, err := d.readSession()
	if err != nil || got["state"] != "ready" {
		t.Fatal(got, err)
	}
	core.close()
	got, err = d.readSession()
	if err != nil || got["state"] != "ready" || lastSession(sock, "d1")["id"] != "s" {
		t.Fatal("the held record is gone:", got, err)
	}
}

// A step that replies retry is asked again with its callback; the callback runs only on a real answer.
func TestAStepThatCouldNotReachTheCoreIsAskedAgain(t *testing.T) {
	calls := 0
	s := &supervisor{wakeW: -1, stepArgv: []string{"/bin/sh", "-c", `echo '{"event":"app-exit","retry":true}'`}}
	s.request("app-exit", func(map[string]any) { calls++ })
	s.startStep()
	job := s.cur
	job.err = <-job.exited
	job.exited <- job.err
	s.pollStep()
	if calls != 0 || len(s.queue) != 1 || s.queue[0].event != "app-exit" {
		t.Fatalf("callbacks %d, queue %+v", calls, s.queue)
	}
}
