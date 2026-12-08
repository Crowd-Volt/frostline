package hostfacts

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"frostline/domain/status"
)

func TestSupervisorLivenessReadsProc(t *testing.T) {
	if l := SupervisorLiveness(os.Getpid(), "no-such-session"); !l.Running || l.Matches || l.InExec || l.BootID == "" {
		t.Fatalf("this process: %+v", l)
	}
	if l := SupervisorLiveness(0, "s1"); l.Running || l.Matches || l.InExec {
		t.Fatalf("pid 0: %+v", l)
	}
}

func TestReadProfilesSkipsBadFilesAndLinks(t *testing.T) {
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "devices")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(dir, 0o700))
	must(os.WriteFile(filepath.Join(dir, "b.json"), []byte(`{"id":"b","name":"B","screen":{"points":[400,800],"scale":2}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "a.json"), []byte(`{"id":"a","screen":{"points":[300,800]}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "bad.json"), []byte(`{"id":"bad","screen":{"points":[10,10]}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "junk.json"), []byte(`{`), 0o600))
	secret := filepath.Join(t.TempDir(), "x.json")
	must(os.WriteFile(secret, []byte(`{"id":"linked","screen":{"points":[500,900]}}`), 0o600))
	must(os.Symlink(secret, filepath.Join(dir, "linked.json")))
	got, err := ReadProfiles(home)
	if err != nil || len(got) != 2 || got[0].ID != "a" || got[1].ID != "b" || got[1].ScreenScale != 2 || got[0].SHA256 == "" {
		t.Fatalf("%+v %v", got, err)
	}
	if got, err := ReadProfiles(t.TempDir()); err != nil || len(got) != 0 {
		t.Fatalf("no directory: %+v %v", got, err)
	}
}

func TestKitReleaseReadsKitFilesThenCore(t *testing.T) {
	home := t.TempDir()
	stack := filepath.Join(home, "stack")
	if err := os.MkdirAll(stack, 0o700); err != nil {
		t.Fatal(err)
	}
	if KitRelease(home) != nil {
		t.Fatal("a release from nothing")
	}
	if err := os.WriteFile(filepath.Join(stack, "core.json"), []byte(`{"release":"canon4.37.6.1"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := KitRelease(home); r == nil || *r != "canon 4.37.6.1" {
		t.Fatalf("%v", r)
	}
	if err := os.WriteFile(filepath.Join(stack, "KIT-FILES.json"), []byte(`{"release":"x canon4.38 y"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := KitRelease(home); r == nil || *r != "canon 4.38" {
		t.Fatalf("%v", r)
	}
}

// More profiles than the work bound still answers, from the first maxProfiles files (REVIEW-1573 N4): never an error.
func TestReadProfilesPastTheBoundStillAnswers(t *testing.T) {
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "devices")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range maxProfiles + 5 {
		body := fmt.Sprintf(`{"id":"p%04d","screen":{"points":[400,800]}}`, i)
		if err := os.WriteFile(filepath.Join(dir, fmt.Sprintf("p%04d.json", i)), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	got, err := ReadProfiles(home)
	if err != nil || len(got) != maxProfiles {
		t.Fatalf("%d %v", len(got), err)
	}
}

// BUG-up-failed-no-reason, on the host: a supervisor that goes through execve (as it does when it parks as the Go worker, just
// after ready) is alive in every read of /proc, including the reads that land inside an execve, where its command line is
// empty. The fake supervisor is a script named frostline.py that execs itself in a loop with `_supervise SID`.
func TestASupervisorInExecveIsAliveInEveryRead(t *testing.T) {
	dir := t.TempDir()
	script := filepath.Join(dir, "frostline.py")
	if err := os.WriteFile(script, []byte("#!/bin/sh\nexec \"$0\" \"$@\"\n"), 0o700); err != nil { //nolint:gosec // the test's own script
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), script, "_supervise", "s1") //nolint:gosec // the test's own script
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	sess := &status.Session{ID: "s1", State: "ready", PID: cmd.Process.Pid, Run: "/r"} // no supervisor_t: past the grace window
	inExec, reads := 0, 0
	for deadline := time.Now().Add(3 * time.Second); time.Now().Before(deadline) && inExec < 20; reads++ {
		l := SupervisorLiveness(cmd.Process.Pid, "s1")
		sess.BootID = l.BootID
		now := float64(time.Now().UnixNano()) / 1e9
		if l.InExec {
			inExec++
		}
		if got := status.Build(&status.Inputs{Session: sess, Liveness: l, Now: now}); got.State != "ready" {
			t.Fatalf("read %d (%+v): state %s reason %s", reads, l, got.State, got.Reason)
		}
	}
	t.Logf("%d reads, %d inside an execve", reads, inExec)
	if inExec == 0 {
		t.Skipf("no read landed inside an execve in %d reads; the race was not exercised", reads)
	}
}
