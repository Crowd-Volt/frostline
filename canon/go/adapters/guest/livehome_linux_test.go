package guest

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"

	"frostline/domain/model"
)

// homeAt makes PREFIX/Users/runner in a new folder under parent and opens the folder, as the root of a device's process.
func homeAt(t *testing.T, parent string) (root *os.File, dir string) {
	t.Helper()
	dir, err := os.MkdirTemp(parent, "livehome-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	if err = os.MkdirAll(filepath.Join(dir, "p", "Users", "runner"), 0o700); err != nil {
		t.Fatal(err)
	}
	if root, err = os.Open(dir); err != nil { //nolint:gosec // a test folder
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = root.Close() })
	return root, dir
}

func onTmpfs(t *testing.T, dir string) bool {
	t.Helper()
	var fs syscall.Statfs_t
	if err := syscall.Statfs(dir, &fs); err != nil {
		t.Fatal(err)
	}
	return fs.Type == tmpfsMagic
}

// A fork copies the live home the core opened: the account's own folder on the device's tmpfs, that very one, and nothing a link of
// the device's points at or that lies on another file system.
func TestTheLiveHomeIsTheAccountsFolderOnATmpfs(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	prefix := model.NewGuestPath("/p")
	const shm = "/dev/shm"
	if !onTmpfs(t, shm) {
		t.Fatalf("%s is no tmpfs here", shm)
	}
	root, dir := homeAt(t, shm)
	home, err := OpenLiveHome(root, prefix, uid)
	if err != nil {
		t.Fatalf("the live home: %v", err)
	}
	defer func() { _ = home.Close() }()
	got, err := home.Stat()
	if err != nil {
		t.Fatal(err)
	}
	if want, statErr := os.Stat(filepath.Join(dir, "p", "Users", "runner")); statErr != nil || !os.SameFile(got, want) {
		t.Fatalf("opened another folder: %v", statErr)
	}
	if other, err := OpenLiveHome(root, prefix, uid+1); !errors.Is(err, ErrOwner) {
		t.Errorf("another account's home: %v %v", other, err)
	}
	if err := os.Symlink("p", filepath.Join(dir, "linked")); err != nil {
		t.Fatal(err)
	}
	if other, err := OpenLiveHome(root, model.NewGuestPath("/linked"), uid); err == nil {
		t.Errorf("a home behind a link was opened: %v", other.Name())
	}
	for _, parent := range []string{t.TempDir(), "/var/tmp"} {
		if onTmpfs(t, parent) {
			continue
		}
		disk, _ := homeAt(t, parent)
		if other, err := OpenLiveHome(disk, prefix, uid); !errors.Is(err, ErrEscape) {
			t.Errorf("a home that is not on a tmpfs: %v %v", other, err)
		}
		return
	}
	t.Log("no folder off a tmpfs here: a home on another file system was not tried")
}
