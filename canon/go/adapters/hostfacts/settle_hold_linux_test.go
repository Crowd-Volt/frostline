package hostfacts

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
)

func settleFiles(t *testing.T, folder string) []string {
	t.Helper()
	found, err := filepath.Glob(filepath.Join(folder, statelayout.SettleHoldPrefix+"*"))
	if err != nil {
		t.Fatal(err)
	}
	return found
}

// While a device's watch runs its file is locked and names the time the watch ends by; when it ends the file is gone and the
// lock is free. A device without a folder gets nothing.
func TestAWatchLocksAFileInItsDevicesFolderWhileItRuns(t *testing.T) {
	state := t.TempDir()
	folder := statelayout.DeviceRoot(state, "d1")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	hold := SettleHolder(state)
	until := time.Now().Add(5 * time.Second)
	release := hold("d1", until)
	files := settleFiles(t, folder)
	if len(files) != 1 {
		t.Fatalf("%d settle files while the watch runs: %v", len(files), files)
	}
	body, err := os.ReadFile(files[0])
	if err != nil {
		t.Fatal(err)
	}
	if got, perr := strconv.ParseInt(strings.TrimSpace(string(body)), 10, 64); perr != nil || got != until.UnixMilli() {
		t.Fatalf("the file says %q, want %d", body, until.UnixMilli())
	}
	other, err := os.Open(files[0])
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = other.Close() }()
	if err := unix.Flock(int(other.Fd()), unix.LOCK_SH|unix.LOCK_NB); err == nil { //nolint:gosec // a file descriptor
		t.Fatal("another opener took the lock while the watch ran")
	}
	again := hold("d1", until) // a second watch of the device: its own file, no clash
	if len(settleFiles(t, folder)) != 2 {
		t.Fatalf("a second watch shares the first's file: %v", settleFiles(t, folder))
	}
	again()
	release()
	if left := settleFiles(t, folder); len(left) != 0 {
		t.Fatalf("settle files left after the watches ended: %v", left)
	}
	if err := unix.Flock(int(other.Fd()), unix.LOCK_SH|unix.LOCK_NB); err != nil { //nolint:gosec // a file descriptor
		t.Fatalf("the lock outlived its watch: %v", err)
	}
	hold("no-such-device", until)() // nothing to mark, nothing to fail
	if _, err := os.Stat(statelayout.DeviceRoot(state, "no-such-device")); err == nil {
		t.Fatal("a device folder was made for a device the host does not know")
	}
}
