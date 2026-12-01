package hostfacts

import (
	"os"
	"path/filepath"
	"testing"

	"golang.org/x/sys/unix"
)

func TestRealpathFollowsLinksAndKeepsWhatIsAbsent(t *testing.T) {
	t.Parallel()
	root := realpath(t.TempDir())
	if err := os.MkdirAll(filepath.Join(root, "a", "b"), 0o700); err != nil {
		t.Fatal(err)
	}
	for link, target := range map[string]string{"rel": "a/b", "abs": filepath.Join(root, "a"), "up": "a/../a/b", "loop": "loop2", "loop2": "loop"} {
		if err := os.Symlink(target, filepath.Join(root, link)); err != nil {
			t.Fatal(err)
		}
	}
	for path, want := range map[string]string{
		filepath.Join(root, "rel", "x", "y"):          filepath.Join(root, "a", "b", "x", "y"),
		filepath.Join(root, "abs", "b", "..", "b"):    filepath.Join(root, "a", "b"),
		filepath.Join(root, "up"):                     filepath.Join(root, "a", "b"),
		filepath.Join(root, "a", "..", "a", "b", "."): filepath.Join(root, "a", "b"),
	} {
		if got := realpath(path); got != want {
			t.Errorf("realpath(%s) = %s, want %s", path, got, want)
		}
	}
	if got := realpath(filepath.Join(root, "loop")); got == "" { // a loop is left as it is, and ends
		t.Error("a loop of links answered nothing")
	}
}

func TestLookSaysWhatIsThere(t *testing.T) {
	t.Parallel()
	dir := realpath(t.TempDir())
	empty, full := filepath.Join(dir, "empty"), filepath.Join(dir, "full")
	if err := os.WriteFile(empty, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(full, []byte("abc"), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(full, link); err != nil {
		t.Fatal(err)
	}
	w := FileWatch{State: dir}
	if got := w.Look(empty); !got.Exists || got.Bytes != 0 || got.Denied || got.Real != empty {
		t.Errorf("empty: %+v", got)
	}
	if got := w.Look(link); !got.Exists || got.Bytes != 3 || got.Real != full { // judged = looked at: the link's target
		t.Errorf("link: %+v", got)
	}
	if got := w.Look(filepath.Join(dir, "nothing")); got.Exists || got.Denied || got.Errno != 0 {
		t.Errorf("absent: %+v", got)
	}
	if got := w.Look(filepath.Join(full, "below")); got.Exists || got.Errno == 0 { // ENOTDIR
		t.Errorf("below a file: %+v", got)
	}
}

func TestDeviceTreesAreTheDevicesFoldersWithLinksResolved(t *testing.T) {
	t.Parallel()
	state := realpath(t.TempDir())
	devices := filepath.Join(state, "frostline-agent", "devices")
	if err := os.MkdirAll(filepath.Join(devices, "alice"), 0o700); err != nil {
		t.Fatal(err)
	}
	outside := filepath.Join(state, "elsewhere")
	if err := os.MkdirAll(outside, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(devices, "bob")); err != nil {
		t.Fatal(err)
	}
	got, err := FileWatch{State: state}.DeviceTrees()
	if err != nil || got["alice"] != filepath.Join(devices, "alice") || got["bob"] != outside {
		t.Fatalf("%v %v", got, err)
	}
	if none, err := (FileWatch{State: t.TempDir()}).DeviceTrees(); err != nil || len(none) != 0 {
		t.Fatalf("a box with no devices: %v %v", none, err)
	}
}

// What is judged is what is measured: a path with a link in it opens nothing (the folder was swapped for a link after it was
// resolved), and a file opened answers by the path of the object it opened, not by the name it was asked for.
func TestLookJudgesTheObjectItOpened(t *testing.T) {
	t.Parallel()
	dir := realpath(t.TempDir())
	if err := os.MkdirAll(filepath.Join(dir, "mine"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(dir, "theirs"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "theirs", "f"), []byte("secret"), 0o600); err != nil {
		t.Fatal(err)
	}
	w := FileWatch{State: dir}
	if got := w.Look(filepath.Join(dir, "theirs", "f")); !got.Exists || got.Bytes != 6 || got.Real != filepath.Join(dir, "theirs", "f") {
		t.Fatalf("%+v", got)
	}
	// "mine" becomes a link to "theirs" after a caller's path was resolved: opening the old resolved name fails, it never reads through
	if err := os.Remove(filepath.Join(dir, "mine")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(dir, "theirs"), filepath.Join(dir, "mine")); err != nil {
		t.Fatal(err)
	}
	fd, err := unix.Openat2(unix.AT_FDCWD, filepath.Join(dir, "mine", "f"), &unix.OpenHow{Flags: unix.O_PATH, Resolve: unix.RESOLVE_NO_SYMLINKS})
	if err == nil {
		_ = unix.Close(fd)
		t.Fatal("a path through a link was opened")
	}
	if got := w.Look(filepath.Join(dir, "mine", "f")); got.Real != filepath.Join(dir, "theirs", "f") {
		t.Fatalf("a fresh look resolves the link, and so judges the folder it really is in: %+v", got)
	}
}
