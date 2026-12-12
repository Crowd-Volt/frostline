package pyruntime

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// controlRoot is a state folder with one launch's control folder, as the runner makes it.
func controlRoot(t *testing.T) (ports.ControlRef, string) {
	t.Helper()
	root := t.TempDir()
	const launch = "20261206T101010Z-abcd"
	dir := filepath.Join(root, "control", launch)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(root, "control"), 0o750); err != nil { //nolint:gosec // the host's control root, as the runner makes it
		t.Fatal(err)
	}
	return ports.ControlRef{Root: root, Launch: launch, UID: uint32(os.Getuid())}, dir //nolint:gosec // a uid
}

func TestPublishControlWritesByRenameAndWaitsForTheFolderLockABoundedTime(t *testing.T) {
	ref, dir := controlRoot(t)
	if err := PublishControl(t.Context(), ref, "teardown", []byte(`{"t": 1.5}`)); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(filepath.Join(dir, "teardown")); err != nil || string(got) != `{"t": 1.5}` { //nolint:gosec // the test's own folder
		t.Fatalf("%q %v", got, err)
	}
	held, err := os.Open(dir) //nolint:gosec // the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = held.Close() }()
	if err := unix.Flock(int(held.Fd()), unix.LOCK_EX); err != nil { // run.sh holds it
		t.Fatal(err)
	}
	start := time.Now()
	if err := PublishControl(t.Context(), ref, "teardown", []byte(`{"t": 2.5}`)); err == nil {
		t.Fatal("a write under another's lock went ahead")
	}
	if waited := time.Since(start); waited < controlLockWait || waited > controlLockWait+time.Second {
		t.Fatalf("waited %v for the lock", waited)
	}
	if err := PublishControl(t.Context(), ref, ".teardown.tmp", nil); err == nil {
		t.Fatal("a hidden name was published")
	}
}
