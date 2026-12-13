package appstore

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

// The install lock is a file a device cannot open: under a state folder every device tree hides, never under apps/ (which a
// device sees), and the one frostline_human.app_install_lock takes (State/control-socket/app-install.lock).
func TestInstallLockIsInAFolderEveryDeviceTreeHides(t *testing.T) {
	// stack/tools/frostline_nsguard.py MANDATORY_STATE_HIDES: the state folders every device tree hides
	mandatoryStateHides := []string{"view", "control-socket", "core-io"}
	s := testStore(t)
	lock := filepath.Join(s.State, "control-socket", "app-install.lock")
	unlock, err := s.lock()
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	rel, err := filepath.Rel(s.State, lock)
	if err != nil {
		t.Fatal(err)
	}
	if top, _, _ := strings.Cut(rel, string(filepath.Separator)); !slices.Contains(mandatoryStateHides, top) {
		t.Fatalf("the install lock is at $STATE/%s, which no device tree hides", rel)
	}
	fd, err := unix.Open(lock, unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		t.Fatalf("the lock is not at %s: %v", lock, err)
	}
	defer func() { _ = unix.Close(fd) }()
	if err := unix.Flock(fd, unix.LOCK_SH|unix.LOCK_NB); !errors.Is(err, unix.EWOULDBLOCK) {
		t.Fatalf("lock() does not hold %s: flock answered %v", lock, err)
	}
	if _, err := os.Lstat(filepath.Join(s.State, "apps", ".app-install.lock")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a lock file is under apps/: %v", err)
	}
}

// The lock older kits took under apps/ is removed the first time the lock is taken: nothing takes it any more.
func TestTheOldInstallLockIsRemoved(t *testing.T) {
	s := testStore(t)
	old := filepath.Join(s.State, "apps", ".app-install.lock")
	if err := os.MkdirAll(filepath.Dir(old), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(old, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	unlock, err := s.lock()
	if err != nil {
		t.Fatal(err)
	}
	unlock()
	if _, err := os.Lstat(old); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the old lock stayed: %v", err)
	}
}
