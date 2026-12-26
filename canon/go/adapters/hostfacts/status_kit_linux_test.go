package hostfacts

import (
	"fmt"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
	"frostline/domain/status"
	"frostline/internal/events"
)

// TestSupervisorLivenessKnowsTheTaskByItsInode: this process runs under its own pidfs inode, under no other and not as pid 0.
func TestSupervisorLivenessKnowsTheTaskByItsInode(t *testing.T) {
	ino, ok := events.Inode(os.Getpid())
	if !ok {
		t.Fatal("no pidfs inode for this process")
	}
	if l := SupervisorLiveness(os.Getpid(), ino); !l.Runs || l.BootID == "" {
		t.Fatalf("this process: %+v", l)
	}
	if l := SupervisorLiveness(os.Getpid(), ino+1); l.Runs {
		t.Fatalf("another inode: %+v", l)
	}
	if l := SupervisorLiveness(os.Getpid(), 0); l.Runs { // a record with a pid and no inode names no supervisor
		t.Fatalf("inode 0: %+v", l)
	}
	if l := SupervisorLiveness(0, ino); l.Runs {
		t.Fatalf("pid 0: %+v", l)
	}
}

// What the core's channel to a supervisor says of its server is told with its liveness: nothing where there is no channel.
func TestLivenessSaysWhetherTheSupervisorsServerServes(t *testing.T) {
	ino, ok := events.Inode(os.Getpid())
	if !ok {
		t.Fatal("no pidfs inode for this process")
	}
	if l := SupervisorLiveness(os.Getpid(), ino); l.Serving != nil {
		t.Fatal("known to serve or not, with no channel")
	}
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	id := ctrlchan.ID{PID: int32(os.Getpid()), Ino: ino} //nolint:gosec // a pid
	if err := ctrlchan.ForCore(slog.New(slog.DiscardHandler)).Bind(id, fds[0]); err != nil {
		t.Fatal(err)
	}
	l := SupervisorLiveness(os.Getpid(), ino)
	if l.Serving == nil {
		t.Fatal("the channel is there and nobody is told")
	}
	if _, err := syscall.Write(fds[1], []byte{'U'}); err != nil {
		t.Fatal(err)
	}
	select {
	case <-l.Serving:
	case <-time.After(3 * time.Second):
		t.Error("it serves and nobody is told")
	}
	_ = syscall.Close(fds[1]) // its end drops the channel again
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
// after ready) is alive in every read, including the reads that land inside an execve: the pidfs inode its record names is
// the same before, during and after one. The fake supervisor is a script that execs itself in a loop.
func TestASupervisorInExecveIsAliveInEveryRead(t *testing.T) {
	dir := t.TempDir()
	script := filepath.Join(dir, "frostline.py")
	execs := filepath.Join(dir, "execs")
	if err := os.WriteFile(script, []byte("#!/bin/sh\necho >> \"$EXECS\"\nexec \"$0\" \"$@\"\n"), 0o700); err != nil { //nolint:gosec // the test's own script
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), script, "_supervise", "s1") //nolint:gosec // the test's own script
	cmd.Env = append(os.Environ(), "EXECS="+execs)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	ino, ok := events.Inode(cmd.Process.Pid)
	if !ok {
		t.Fatal("no pidfs inode for the fake supervisor")
	}
	sess := &status.Session{ID: "s1", State: "ready", PID: cmd.Process.Pid, Ino: ino, Run: "/r"}
	reads := 0
	for deadline := time.Now().Add(2 * time.Second); time.Now().Before(deadline); reads++ {
		l := SupervisorLiveness(cmd.Process.Pid, ino)
		sess.BootID = l.BootID
		now := float64(time.Now().UnixNano()) / 1e9
		if got := status.Build(&status.Inputs{Session: sess, Liveness: l, Now: now}); got.State != "ready" {
			t.Fatalf("read %d (%+v): state %s reason %s", reads, l, got.State, got.Reason)
		}
	}
	n := 0
	if b, err := os.ReadFile(execs); err == nil { //nolint:gosec // the test's own file
		n = len(b)
	}
	t.Logf("%d reads over %d execs", reads, n)
	if n < 10 {
		t.Fatalf("only %d execs in the window: the reads did not race an execve", n)
	}
}
