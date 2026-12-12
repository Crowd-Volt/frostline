package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// gdtL4Box is two devices with a pending refill each, d1 sorting before d2 (the order the withdrawal walks them).
func gdtL4Box(t *testing.T) *stopBox {
	t.Helper()
	b := newStopBox(t)
	for _, dev := range []string{"d1", "d2"} {
		mustWrite(t, filepath.Join(b.agent(), "devices", dev, "pool-refill.json"), `{}`)
		mustWrite(t, filepath.Join(b.agent(), "devices", dev, "pool-epoch"), "4")
	}
	return b
}

func gdtL4HasRefill(t *testing.T, b *stopBox, dev string) bool {
	t.Helper()
	_, err := os.Lstat(filepath.Join(b.agent(), "devices", dev, "pool-refill.json"))
	return err == nil
}

func gdtL4Epoch(t *testing.T, b *stopBox, dev string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(b.agent(), "devices", dev, "pool-epoch")) //nolint:gosec // the fixture
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

// L4-b (root ruling 12-08): a pool lock that cannot be opened (here a folder in its place) is not skipped in silence: the device is
// left as it is and named, with why, in the answer, so the verb can fail the call; the withdrawal still goes on to the next device
// and answers without an error. Python's os.open raised and refused the call.
func TestAllBeginNamesADeviceWhoseLockCannotBeOpenedAndGoesOn(t *testing.T) {
	b := gdtL4Box(t)
	if err := os.MkdirAll(filepath.Join(b.agent(), "devices", "d1", "pool.lock"), 0o700); err != nil {
		t.Fatal(err)
	}
	got, err := (&Stopper{State: b.state, LockWait: 200 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true})
	if err != nil {
		t.Fatalf("the withdrawal refused: %v", err)
	}
	if string(got.Withdrawn) != `["d2"]` {
		t.Fatalf("withdrawn %s", got.Withdrawn)
	}
	if len(got.Unwithdrawn) != 1 || got.Unwithdrawn[0].Device != "d1" || !strings.Contains(got.Unwithdrawn[0].Why, "could not be opened") {
		t.Fatalf("not withdrawn: %+v", got.Unwithdrawn)
	}
	if !gdtL4HasRefill(t, b, "d1") || gdtL4Epoch(t, b, "d1") != "4" {
		t.Fatal("the device whose lock could not be opened was changed")
	}
	if gdtL4HasRefill(t, b, "d2") || gdtL4Epoch(t, b, "d2") != "5" {
		t.Fatal("the next device was not withdrawn")
	}
}

// L4-b (same rule): a lock held past the wait is a device left as it is, and it is named too: its refill may still start a standby
// after the snapshot, which is what the failed answer tells the user to run down again for.
func TestAllBeginNamesADeviceWhoseLockStaysHeld(t *testing.T) {
	b := gdtL4Box(t)
	held, err := os.OpenFile(filepath.Join(b.agent(), "devices", "d1", "pool.lock"), os.O_RDWR|os.O_CREATE, 0o600) //nolint:gosec // the fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = held.Close() })
	if err = syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil { //nolint:gosec // an fd
		t.Fatal(err)
	}
	got, err := (&Stopper{State: b.state, LockWait: 100 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true})
	if err != nil || string(got.Withdrawn) != `["d2"]` {
		t.Fatalf("withdrawn %s, %v", got.Withdrawn, err)
	}
	if len(got.Unwithdrawn) != 1 || got.Unwithdrawn[0].Device != "d1" || !strings.Contains(got.Unwithdrawn[0].Why, "stayed held") {
		t.Fatalf("not withdrawn: %+v", got.Unwithdrawn)
	}
}

// L4-c (INTENDED hardening): a pool lock that is a symbolic link is not followed (O_NOFOLLOW): the device is left as it is and named (as
// L4-b), and the link's target is not locked or touched. Python opened it through the link.
func TestAllBeginDoesNotFollowASymlinkedPoolLock(t *testing.T) {
	b := gdtL4Box(t)
	target := filepath.Join(t.TempDir(), "elsewhere")
	mustWrite(t, target, "keep")
	if err := os.Symlink(target, filepath.Join(b.agent(), "devices", "d1", "pool.lock")); err != nil {
		t.Fatal(err)
	}
	got, err := (&Stopper{State: b.state, LockWait: 200 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true})
	if err != nil || string(got.Withdrawn) != `["d2"]` {
		t.Fatalf("withdrawn %s, %v", got.Withdrawn, err)
	}
	if len(got.Unwithdrawn) != 1 || got.Unwithdrawn[0].Device != "d1" {
		t.Fatalf("the symlinked lock's device is not named: %+v", got.Unwithdrawn)
	}
	if !gdtL4HasRefill(t, b, "d1") || gdtL4Epoch(t, b, "d1") != "4" {
		t.Fatal("the device behind the symlinked lock was withdrawn")
	}
	if raw, _ := os.ReadFile(target); string(raw) != "keep" { //nolint:gosec // the fixture
		t.Fatalf("the link's target was written: %q", raw)
	}
}

// L4-d (INTENDED): a call cancelled while it waits for a device's lock stops the withdrawal with the cancellation as its error, and
// the devices after it are not withdrawn or bumped. (A lock held past the wait names its device and the call goes on; see L4-b.)
func TestAllBeginStopsWhenTheCallIsCancelledWhileWaitingForALock(t *testing.T) {
	b := gdtL4Box(t)
	held, err := os.OpenFile(filepath.Join(b.agent(), "devices", "d1", "pool.lock"), os.O_RDWR|os.O_CREATE, 0o600) //nolint:gosec // the fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = held.Close() })
	if err = syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil { //nolint:gosec // an fd
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	time.AfterFunc(100*time.Millisecond, cancel)
	got, err := (&Stopper{State: b.state, LockWait: time.Minute}).AllBegin(ctx, ports.RunAs{Solo: true})
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("withdrawn %s, error %v: want the cancellation", got.Withdrawn, err)
	}
	if !gdtL4HasRefill(t, b, "d2") || gdtL4Epoch(t, b, "d2") != "4" {
		t.Fatal("the withdrawal went on past the cancelled call")
	}
}

// L4-e (INTENDED): the bumped epoch file is mode 0644 (Python's was whatever its umask gave), whatever the temporary's own mode.
func TestAllBeginLeavesTheEpochFileMode0644(t *testing.T) {
	b := gdtL4Box(t)
	if _, err := (&Stopper{State: b.state, LockWait: 200 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true}); err != nil {
		t.Fatal(err)
	}
	st, err := os.Stat(filepath.Join(b.agent(), "devices", "d1", "pool-epoch"))
	if err != nil {
		t.Fatal(err)
	}
	if st.Mode().Perm() != 0o644 {
		t.Fatalf("epoch mode %v", st.Mode().Perm())
	}
}
