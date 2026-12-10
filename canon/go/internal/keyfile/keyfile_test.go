package keyfile_test

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/keyfile"
)

// The first Load makes the key, 0600, and every later Load (and every opener racing it) gets the same bytes.
func TestLoadMakesTheKeyOnceAndKeepsIt(t *testing.T) {
	path := filepath.Join(t.TempDir(), "a.key")
	keys := make([][]byte, 8)
	errs := make([]error, len(keys))
	var wg sync.WaitGroup
	for i := range keys {
		wg.Go(func() { keys[i], errs[i] = keyfile.Load(path, 32) })
	}
	wg.Wait()
	for i := range keys {
		if errs[i] != nil || len(keys[i]) != 32 || !bytes.Equal(keys[i], keys[0]) {
			t.Fatalf("opener %d: %x %v (first %x)", i, keys[i], errs[i], keys[0])
		}
	}
	if info, err := os.Lstat(path); err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
		t.Fatalf("key file: %v %v", info, err)
	}
	again, err := keyfile.Load(path, 32)
	if err != nil || !bytes.Equal(again, keys[0]) {
		t.Fatalf("reload: %x %v", again, err)
	}
	if names := dirNames(t, filepath.Dir(path)); len(names) != 1 {
		t.Fatalf("left beside the key: %v", names)
	}
}

// A temp file a crash left between the link and its cleanup is a second name for the key: Load removes it once it is old.
// A fresh one (a creator mid-way) and names Load never makes are left alone.
func TestLoadRemovesTheTempFilesACrashLeft(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "a.key")
	if _, err := keyfile.Load(path, 32); err != nil {
		t.Fatal(err)
	}
	old := time.Now().Add(-time.Hour)
	stale := path + ".0123456789ab.tmp"
	fresh := path + ".ba9876543210.tmp"
	others := []string{path + ".notahexname.tmp", path + ".0123456789.tmp", path + ".zzzzzzzzzzzz.tmp", filepath.Join(dir, "b.key.0123456789ab.tmp"), path + ".0123456789ab"}
	for _, name := range append([]string{stale, fresh}, others...) {
		must(t, os.WriteFile(name, []byte("x\n"), 0o600))
		if name != fresh {
			must(t, os.Chtimes(name, old, old))
		}
	}
	must(t, os.Link(path, path+".aaaaaaaaaaaa.tmp")) // what a crash leaves: the key under its temp name
	must(t, os.Chtimes(path+".aaaaaaaaaaaa.tmp", old, old))
	link := path + ".bbbbbbbbbbbb.tmp" // old too: what keeps it is that it is no regular file
	must(t, os.Symlink(path, link))
	must(t, unix.Lutimes(link, []unix.Timeval{unix.NsecToTimeval(old.UnixNano()), unix.NsecToTimeval(old.UnixNano())}))
	empty := path + ".cccccccccccc.tmp"
	must(t, os.Mkdir(empty, 0o700))
	must(t, os.Chtimes(empty, old, old))

	if _, err := keyfile.Load(path, 32); err != nil {
		t.Fatal(err)
	}
	for _, gone := range []string{stale, path + ".aaaaaaaaaaaa.tmp"} {
		if _, err := os.Lstat(gone); !errors.Is(err, os.ErrNotExist) {
			t.Errorf("%s is still there: %v", filepath.Base(gone), err)
		}
	}
	for _, kept := range append([]string{fresh, link, empty, path}, others...) {
		if _, err := os.Lstat(kept); err != nil {
			t.Errorf("%s was removed: %v", filepath.Base(kept), err)
		}
	}
}

// Anything but a private regular file holding a key of the size asked for is refused, and never replaced.
func TestLoadRefusesAKeyItDoesNotHoldAlone(t *testing.T) {
	for name, c := range map[string]struct {
		spoil   func(t *testing.T, path string)
		damaged bool
	}{
		"group-readable": {func(t *testing.T, path string) { must(t, os.Chmod(path, 0o640)) }, false}, // #nosec G302 -- readable by the group on purpose
		"a link": {func(t *testing.T, path string) {
			must(t, os.Rename(path, path+".real"))
			must(t, os.Symlink(path+".real", path))
		}, false},
		"a fifo": {func(t *testing.T, path string) {
			must(t, os.Remove(path))
			must(t, syscall.Mkfifo(path, 0o600))
		}, false},
		"oversize": {func(t *testing.T, path string) { must(t, os.WriteFile(path, bytes.Repeat([]byte("A"), 300), 0o600)) }, false},
		"short": {func(t *testing.T, path string) {
			must(t, os.WriteFile(path, []byte("AAAAAAAAAAAAAAAAAAAAAA==\n"), 0o600))
		}, true},
		"damaged": {func(t *testing.T, path string) { must(t, os.WriteFile(path, []byte("not base64\n"), 0o600)) }, true},
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "a.key")
			if _, err := keyfile.Load(path, 32); err != nil {
				t.Fatal(err)
			}
			c.spoil(t, path)
			before, _ := os.Lstat(path)
			_, err := keyfile.Load(path, 32)
			if err == nil || errors.Is(err, keyfile.ErrDamaged) != c.damaged {
				t.Fatalf("Load: %v (damaged %v)", err, c.damaged)
			}
			if after, _ := os.Lstat(path); !os.SameFile(before, after) {
				t.Fatal("the refused file was replaced")
			}
		})
	}
}

func dirNames(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	must(t, err)
	names := make([]string, 0, len(entries))
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
