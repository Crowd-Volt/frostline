package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// plantFIFO makes a named pipe with no writer at the device's pool.lock. Opened for reading and writing it does not wait on Linux,
// so these tests prove the regular-file check (the device is named at once), and the 5 s bound would catch any open that waits.
func plantFIFO(t *testing.T, b *stopBox, device string) {
	t.Helper()
	dir := filepath.Join(b.agent(), "devices", device)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "pool.lock"), 0o600); err != nil {
		t.Fatal(err)
	}
}

// within runs call and fails the test when it does not return in five seconds (a blocked open); the goroutine is left behind then.
func within(t *testing.T, call func()) {
	t.Helper()
	done := make(chan struct{})
	go func() { call(); close(done) }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the call blocked on the planted pool lock")
	}
}

// R3-5: a pool lock that is a FIFO (or any file that is not a regular one) is refused like a folder in its place: the device is
// named with "could not be opened", the call returns at once and nothing is locked or changed.
func TestAllBeginRefusesAFIFOAtThePoolLockWithoutBlocking(t *testing.T) {
	b := gdtL4Box(t)
	plantFIFO(t, b, "d1")
	var got ports.AllBegun
	var err error
	within(t, func() {
		got, err = (&Stopper{State: b.state, LockWait: 200 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true})
	})
	if err != nil || string(got.Withdrawn) != `["d2"]` {
		t.Fatalf("withdrawn %s, %v", got.Withdrawn, err)
	}
	if len(got.Unwithdrawn) != 1 || got.Unwithdrawn[0].Device != "d1" || !strings.Contains(got.Unwithdrawn[0].Why, "could not be opened") {
		t.Fatalf("the FIFO's device is not named: %+v", got.Unwithdrawn)
	}
	if !gdtL4HasRefill(t, b, "d1") || gdtL4Epoch(t, b, "d1") != "4" {
		t.Fatal("the device behind the FIFO was changed")
	}
}

func TestBeginRefusesAFIFOAtThePoolLockWithoutBlocking(t *testing.T) {
	b := newStopBox(t)
	plantFIFO(t, b, "d1")
	var err error
	within(t, func() {
		_, err = b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
	})
	if err == nil || !strings.Contains(err.Error(), "d1") {
		t.Fatalf("a FIFO at the pool lock did not refuse the stop naming the device: %v", err)
	}
}
