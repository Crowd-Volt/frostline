package lifecycleverbs

import (
	"os/exec"
	"testing"
	"time"
)

// A watched process that is gone already is not a wake: the look just made saw it, and a closed channel would make the wait return
// at once, every time (the documented `up & wait --for ready` sees the previous, ended session's dead supervisor for eight seconds).
func TestAWaitDoesNotSpinOnAProcessThatIsGone(t *testing.T) {
	t.Parallel()
	cmd := exec.CommandContext(t.Context(), "true")
	if err := cmd.Run(); err != nil {
		t.Fatal(err)
	}
	r := &waitRun{pids: []int{cmd.Process.Pid}}
	began := time.Now()
	if !r.awaitEvents(t.Context(), 150*time.Millisecond, make(chan struct{})) {
		t.Fatal("the wait ended with its context")
	}
	if took := time.Since(began); took < 140*time.Millisecond {
		t.Fatalf("the wait returned after %v with only a dead process to watch", took)
	}
}

// A watched process that exits ends the wait; a change of the record ends it too.
func TestAWaitEndsWhenAWatchedProcessExitsOrTheRecordChanges(t *testing.T) {
	t.Parallel()
	cmd := exec.CommandContext(t.Context(), "sleep", "0.3")
	began := time.Now()
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = cmd.Wait() }()
	r := &waitRun{pids: []int{cmd.Process.Pid}}
	r.awaitEvents(t.Context(), 10*time.Second, make(chan struct{}))
	if took := time.Since(began); took > 4*time.Second { // the wait's own limit is ten seconds: only the exit can have ended it
		t.Fatalf("a process that exits at 300 ms ended the wait after %v", took)
	}
	changed := make(chan struct{})
	go func() { time.Sleep(30 * time.Millisecond); close(changed) }()
	began = time.Now()
	(&waitRun{}).awaitEvents(t.Context(), 5*time.Second, changed)
	if took := time.Since(began); took > time.Second {
		t.Fatalf("a record change ended the wait after %v", took)
	}
}
