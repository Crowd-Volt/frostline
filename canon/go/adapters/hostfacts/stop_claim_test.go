package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
	"frostline/ports"
)

func claimDevice(t *testing.T, state, device string) {
	t.Helper()
	if err := os.MkdirAll(statelayout.DeviceRoot(state, device), 0o700); err != nil {
		t.Fatal(err)
	}
}

// B2 (REVIEW-1787): the claim a stop takes is the device's own, and it is let go for the next claim.
func TestAStopWaitsForTheClaimOfItsOwnDeviceOnly(t *testing.T) {
	state := t.TempDir()
	claimDevice(t, state, "alice1")
	claimDevice(t, state, "bob1")
	held, err := StandbyClaim(t.Context(), state, "alice1", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if _, busy := StandbyClaim(t.Context(), state, "alice1", 50*time.Millisecond); !errors.Is(busy, ports.ErrClaimBusy) {
		t.Fatalf("a second claim of the same device: %v", busy)
	}
	other, err := StandbyClaim(t.Context(), state, "bob1", 50*time.Millisecond)
	if err != nil {
		t.Fatalf("another device's claim must not wait for alice1's: %v", err)
	}
	other()
	held()
	again, err := StandbyClaim(t.Context(), state, "alice1", time.Second)
	if err != nil {
		t.Fatalf("after the claim was let go: %v", err)
	}
	again()
}

// A device that has no state folder has no standby: nothing is waited for and nothing is made.
func TestAStopOfADeviceWithoutStateTakesNoLockAndMakesNoFolder(t *testing.T) {
	state := t.TempDir()
	release, err := StandbyClaim(t.Context(), state, "ghost1", time.Second)
	if err != nil || release == nil {
		t.Fatalf("claim of a device with no state: %v", err)
	}
	release()
	if _, serr := os.Stat(filepath.Join(state, "frostline-agent")); !errors.Is(serr, os.ErrNotExist) {
		t.Fatalf("the claim made a folder: %v", serr)
	}
}

// The lock file is never followed: a link in its place is refused, not locked through.
func TestTheClaimLockIsNeverFollowedThroughALink(t *testing.T) {
	state := t.TempDir()
	claimDevice(t, state, "")
	target := filepath.Join(state, "elsewhere")
	if err := os.Symlink(target, statelayout.StandbyClaimLock(state, "")); err != nil {
		t.Fatal(err)
	}
	if _, err := StandbyClaim(t.Context(), state, "", time.Second); err == nil {
		t.Fatal("a lock behind a link was taken")
	}
	if _, serr := os.Lstat(target); !errors.Is(serr, os.ErrNotExist) {
		t.Fatalf("the link's target was created: %v", serr)
	}
}

// The device is a path element: nothing that is not a device name reaches the filesystem.
func TestADeviceNameThatIsAPathIsRefused(t *testing.T) {
	state := t.TempDir()
	for _, name := range []string{"..", "../x", "a/b", ".hidden", "-x", "a b", "0123456789abcdefg"} {
		if _, err := StandbyClaim(t.Context(), state, name, time.Second); err == nil {
			t.Errorf("%q was taken as a device", name)
		}
	}
	for _, name := range []string{"d1", "u1001-bob1", "A-b"} {
		if !validDevice(name) {
			t.Errorf("%q is a device name", name)
		}
	}
}

// The same file Python's `up --warm` opens with fcntl.flock: a lock taken through the helper's path is seen by a plain flock.
func TestTheClaimIsTheLockUpWarmTakes(t *testing.T) {
	state := t.TempDir()
	claimDevice(t, state, "d1")
	release, err := StandbyClaim(t.Context(), state, "d1", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	fd, err := unix.Open(statelayout.StandbyClaimLock(state, "d1"), unix.O_RDWR|unix.O_CREAT, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	if err := unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB); !errors.Is(err, unix.EWOULDBLOCK) {
		t.Fatalf("up --warm's lock was granted while the stop held it: %v", err)
	}
}
