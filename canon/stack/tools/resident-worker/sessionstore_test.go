package main

import (
	"os"
	"path/filepath"
	"testing"
)

// While the core is down the worker goes on with the record it read last; one it never read is unavailable, not absent.
func TestSessionReadsHoldTheLastRecordWhileTheCoreIsDown(t *testing.T) {
	sock := filepath.Join(shortDir(t), "core.sock")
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

// up --state and bet2's prepared devices swap a running session's record to another key. The moved session's control server
// still reads under the key it started with, which now holds another session (or none): every look on the device it was moved
// to answered no-session (MEASURED lab 4, 12-16: a look right after an up --state take). The read names its session, and the
// core answers that session's record wherever it is.
func TestASessionReadFollowsItsRecordWhereASwapMovedIt(t *testing.T) {
	sock := filepath.Join(shortDir(t), "core.sock")
	core := startFakeCore(t, sock)
	core.set(map[string]any{"id": "old-live", "state": "stopping"})
	core.moved = map[string]any{"id": "s", "state": "ready", "generation": 3}
	d := &ctrlDevice{coreSocket: sock, sessionKey: "copy-1", sid: "s"}
	got, err := d.readSession()
	if err != nil || got["id"] != "s" || got["generation"] != float64(3) {
		t.Fatal("not the moved session's record:", got, err)
	}
	core.set(map[string]any{"id": "s", "state": "ready", "generation": 4}) // the key holds it again: read there
	if got, err = d.readSession(); err != nil || got["generation"] != float64(4) {
		t.Fatal("not the key's own record:", got, err)
	}
	core.set(map[string]any{"id": "old-live", "state": "ended"})
	core.moved = nil
	if got, err = d.readSession(); err != nil || len(got) != 0 {
		t.Fatal("an ended session still read as a record:", got, err)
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

// No record the supervisor is given names a socket: the session is read from the account's own core. Dialling the team
// box's old /run/frostline/core.sock, the worker went on with the record it held from the launch, and after a relaunch
// every read of the screen answered "the device is switching generations" (one-person boxes up to 4.38.10).
func TestASessionIsReadFromTheAccountsOwnCore(t *testing.T) {
	run := shortDir(t)
	if err := os.Mkdir(filepath.Join(run, "frostline"), 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_RUNTIME_DIR", run)
	core := startFakeCore(t, filepath.Join(run, "frostline", "core.sock"))
	core.set(map[string]any{"id": "s", "state": "ready", "generation": 2})
	d := &ctrlDevice{sessionKey: "own-core"}
	got, err := d.readSession()
	if err != nil || got["generation"] != float64(2) {
		t.Fatal("not the stored record:", got, err)
	}
}

// A check's rerun runs the tests under a device run folder's TMPDIR (_scratch.run_folder_tmp), so a socket made below
// t.TempDir passed sun_path's 107 bytes: "bind: invalid argument". The tests' sockets are bound below shortDir, whatever TMPDIR
// is. The subtest starts under that TMPDIR (its own t.TempDir would be made there).
func TestASocketBindsUnderTheRerunsTMPDIR(t *testing.T) {
	rerun := filepath.Join(t.TempDir(), "fpc-ee6z0fdk", "x2005", "fl-tests-qappxdhu", "launch", "r", "tests")
	if err := os.MkdirAll(rerun, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("TMPDIR", rerun)
	t.Run("the account's own core socket", func(t *testing.T) {
		run := shortDir(t)
		if err := os.Mkdir(filepath.Join(run, "frostline"), 0o700); err != nil {
			t.Fatal(err)
		}
		sock := filepath.Join(run, "frostline", "core.sock") // the longest socket path these tests make
		if len(sock) >= 108 {
			t.Fatalf("%d bytes, over sun_path: %s", len(sock), sock)
		}
		startFakeCore(t, sock)
	})
}
