package lforward

import (
	"os"
	"path/filepath"
	"testing"
)

func TestTheAllowlistStartsEmptyAndRoundTrips(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	if len(store.Allowed()) != 0 {
		t.Fatal("a fresh machine allows something")
	}
	if list, err := store.Allow("localhost:8081", "metro.local:8081"); err != nil || len(list) != 2 {
		t.Fatalf("%v %v", list, err)
	}
	if list, err := store.Allow("localhost:8081"); err != nil || len(list) != 2 {
		t.Fatalf("a repeated entry was added twice: %v %v", list, err)
	}
	if list, err := store.Disallow("localhost:8081"); err != nil || len(list) != 1 || list[0] != "metro.local:8081" {
		t.Fatalf("%v %v", list, err)
	}
	info, err := os.Stat(filepath.Join(store.Root, "forward-allow.json"))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("%v %v", info, err)
	}
}

// A file this machine cannot trust allows nothing: writable by others, a link, damaged.
func TestAnUntrustedAllowlistAllowsNothing(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	if _, err := store.Allow("localhost:8081"); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(store.Root, "forward-allow.json")
	if err := os.Chmod(path, 0o666); err != nil { //nolint:gosec // the test makes it writable by others
		t.Fatal(err)
	}
	if len(store.Allowed()) != 0 {
		t.Fatal("an allowlist anyone can write was believed")
	}
	_ = os.Remove(path)
	target := filepath.Join(store.Root, "target.json")
	if err := writePrivate(target, []byte(`{"targets":["localhost:8081"]}`)); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	if len(store.Allowed()) != 0 {
		t.Fatal("an allowlist that is a link was believed")
	}
	_ = os.Remove(path)
	_ = writePrivate(path, []byte(`{"targets":`))
	if len(store.Allowed()) != 0 {
		t.Fatal("a damaged allowlist was believed")
	}
}

func TestAForwardFolderAnotherAccountCouldWriteIsRefused(t *testing.T) {
	dir := filepath.Join(privateRoot(t), "forward")
	if err := os.Mkdir(dir, 0o777); err != nil { //nolint:gosec // the test makes an open folder
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o777); err != nil { //nolint:gosec // as above
		t.Fatal(err)
	}
	if err := ensurePrivateDir(dir); err == nil {
		t.Fatal("a folder others can write was accepted")
	}
}

func TestOnlyOneDaemonHoldsAForwardsLock(t *testing.T) {
	path := filepath.Join(privateRoot(t), "x.lock")
	first, err := AcquireLock(path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = AcquireLock(path); err == nil {
		t.Fatal("two daemons took one lock")
	}
	if !LockHeld(path) {
		t.Fatal("a held lock reads as free")
	}
	_ = first.Close()
	if LockHeld(path) {
		t.Fatal("a released lock reads as held")
	}
}
