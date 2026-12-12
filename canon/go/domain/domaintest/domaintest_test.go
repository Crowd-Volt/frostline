package domaintest

import (
	"fmt"
	"runtime"
	"testing"
	"time"
)

// fakeTB records NoneStarted's verdict; its cleanups run when the test asks.
type fakeTB struct {
	testing.TB
	cleanups []func()
	errors   []string
}

func (f *fakeTB) Helper()           {}
func (f *fakeTB) Cleanup(fn func()) { f.cleanups = append(f.cleanups, fn) }
func (f *fakeTB) Errorf(format string, args ...any) {
	f.errors = append(f.errors, fmt.Sprintf(format, args...))
}

func (f *fakeTB) end() {
	for i := len(f.cleanups) - 1; i >= 0; i-- {
		f.cleanups[i]()
	}
}

func TestNoneStartedFailsOnlyWhenTheTestLeavesAGoroutine(t *testing.T) {
	// a goroutine that outlives the check's start and exits before its end: what an earlier test can leave behind
	leftover, release := make(chan struct{}), make(chan struct{})
	go func() { close(leftover); <-release }()
	<-leftover
	f := &fakeTB{}
	NoneStarted(f)
	before := runtime.NumGoroutine()
	close(release)
	for i := 0; runtime.NumGoroutine() >= before; i++ {
		if i == 1000 {
			t.Fatal("the leftover goroutine did not exit")
		}
		time.Sleep(time.Millisecond)
	}
	f.end()
	if len(f.errors) != 0 {
		t.Fatalf("a goroutine that ended during the test was a finding: %v", f.errors)
	}

	started := make(chan struct{})
	stop := make(chan struct{})
	defer close(stop)
	f = &fakeTB{}
	NoneStarted(f)
	go func() { close(started); <-stop }()
	<-started
	f.end()
	if raceDetector && len(f.errors) != 0 {
		t.Fatalf("under -race the check is off, got %v", f.errors)
	}
	if !raceDetector && len(f.errors) != 1 {
		t.Fatalf("a goroutine the test left running was no finding: %v", f.errors)
	}
}
