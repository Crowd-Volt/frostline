package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/caffeineduck/goru/hostfunc"
)

// A run loads the installer's cache only when its owner holds it alone (root, in a kit), nothing in it is writable by the
// run, and every file matches the installer's pin. Here the test's own account stands in for root.
func TestCacheIsTrustedOnlyAsFilled(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root can write every entry") // the gate runs as an account
	}
	me := uint32(os.Getuid()) // #nosec G115 -- a uid
	parent := t.TempDir()
	err := os.Chmod(parent, 0o755) // #nosec G302 -- as a kit's tools folder is (the umask may leave it group-writable)
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(parent, cacheName)
	if err := fillCache(dir); err != nil {
		t.Fatal(err)
	}
	pin, err := os.ReadFile(dir + pinSuffix)
	if err != nil || strings.Count(string(pin), "\n") != 1 {
		t.Fatalf("pin %q: %v", pin, err)
	}
	if got := trusted(dir, me); got != "" {
		t.Fatalf("a cache this account can write was used: %q", got)
	}
	lock(t, dir)
	err = os.Chmod(dir+pinSuffix, 0o444) // #nosec G302 -- the pin as the installer leaves it, read-only
	if err != nil {
		t.Fatal(err)
	}
	if got := trusted(dir, me); got != dir {
		t.Fatalf("the filled, read-only cache was not used: %q", got)
	}
	if got := trusted(dir, me+1); got != "" {
		t.Fatalf("a cache of another owner was used: %q", got)
	}
	if got := trusted(filepath.Join(t.TempDir(), "missing"), me); got != "" {
		t.Fatalf("a missing cache was used: %q", got)
	}
	inner, _ := filepath.Glob(filepath.Join(dir, "*", "*"))
	if len(inner) != 1 {
		t.Fatalf("cache entries: %v", inner)
	}
	// A changed byte, an unpinned file or a missing pin each refuse the whole cache.
	unlock := func(path string, mode os.FileMode) {
		err := os.Chmod(path, mode)
		if err != nil {
			t.Fatal(err)
		}
	}
	unlock(inner[0], 0o600)
	original, err := os.ReadFile(inner[0])
	if err != nil || len(original) == 0 {
		t.Fatalf("read the cache entry: %v", err)
	}
	changed := append([]byte(nil), original...)
	changed[len(changed)/2] ^= 1
	err = os.WriteFile(inner[0], changed, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	unlock(inner[0], 0o444)
	if got := trusted(dir, me); got != "" {
		t.Fatalf("a changed cache file was used: %q", got)
	}
	unlock(inner[0], 0o600)
	err = os.WriteFile(inner[0], original, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	unlock(inner[0], 0o444)
	if got := trusted(dir, me); got != dir {
		t.Fatalf("the restored cache was not used: %q", got)
	}
	unlock(filepath.Dir(inner[0]), 0o755)
	err = os.WriteFile(filepath.Join(filepath.Dir(inner[0]), "planted"), []byte("x"), 0o444)
	if err != nil {
		t.Fatal(err)
	}
	unlock(filepath.Dir(inner[0]), 0o555)
	if got := trusted(dir, me); got != "" {
		t.Fatalf("a cache with an unpinned file was used: %q", got)
	}
	unlock(parent, 0o777) // #nosec G302 -- the test opens the parent to everyone
	if got := trusted(dir, me); got != "" {
		t.Fatalf("a cache in a world-writable folder was used: %q", got)
	}
	unlock(parent, 0o700)
}

// A read-only cache that holds no entry for this worker (another CPU, another wazero) compiles in memory and writes nothing.
func TestCacheMissCompilesInMemory(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root can write every entry")
	}
	dir := filepath.Join(t.TempDir(), cacheName)
	err := os.MkdirAll(dir, 0o755)
	if err != nil {
		t.Fatal(err)
	}
	lock(t, dir)
	engine, err := newEngine(hostfunc.NewRegistry(), trusted(dir, uint32(os.Getuid()))) // #nosec G115 -- a uid
	if err != nil {
		t.Fatal(err)
	}
	_ = engine.Close()
	left, _ := os.ReadDir(dir)
	if len(left) != 0 {
		t.Fatalf("a run wrote into the cache: %v", left)
	}
}

// lock makes every entry of dir read-only, and writable again when the test ends (so it can be removed).
func lock(t *testing.T, dir string) {
	t.Helper()
	set := func(dirs, files os.FileMode) {
		var paths []string
		_ = filepath.WalkDir(dir, func(path string, _ os.DirEntry, err error) error {
			paths = append(paths, path)
			return err
		})
		for i := len(paths) - 1; i >= 0; i-- { // the deepest first: a folder is changed after what it holds
			mode := files
			if info, err := os.Stat(paths[i]); err == nil && info.IsDir() {
				mode = dirs
			}
			err := os.Chmod(paths[i], mode)
			if err != nil {
				t.Fatal(err)
			}
		}
	}
	set(0o555, 0o444)
	t.Cleanup(func() { set(0o755, 0o644) })
}
