package main

import (
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

var consumedForms = []string{"frostline-text-cmd-%d.taken", "frostline-text-cmd-%d.started", "frostline-text-result-%d.json",
	"frostline-plan-result-%d.json"}

func putConsumed(t *testing.T, dir string, from, to int) []string {
	t.Helper()
	var paths []string
	for k := from; k <= to; k++ {
		for _, f := range consumedForms {
			path := filepath.Join(dir, fmt.Sprintf(f, k))
			if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
				t.Fatal(err)
			}
			paths = append(paths, path)
		}
	}
	return paths
}

func pinDir(t *testing.T, dir string) int {
	t.Helper()
	fd, err := syscall.Open(dir, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Close(fd) })
	return fd
}

func missing(paths []string) []string {
	var out []string
	for _, p := range paths {
		if _, err := os.Lstat(p); err != nil {
			out = append(out, p)
		}
	}
	return out
}

// density-6: pruneMailbox is frostline_core.prune_mailbox for the control server's calls: after command n was answered, every
// 32nd one removes that channel's consumed files of the mailboxReach numbers below n-64 through the pinned directory, and
// nothing a reader still needs.
func TestPruneMailboxRemovesOnlyConsumedFilesBelowTheWindow(t *testing.T) {
	dir := t.TempDir()
	putConsumed(t, dir, 1, 96)
	kept := []string{"frostline-text-cmd-2.txt", "frostline-input-plan-3.bin", "frostline-hosted-41-text-cmd-1.taken",
		"frostline-hosted-41-text-result-1.json", "frostline-text-result-3.json.tmp", "uis-initialization-5.json"}
	for _, name := range kept {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	outside := filepath.Join(t.TempDir(), "host-file")
	if err := os.WriteFile(outside, []byte("host"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(dir, "frostline-text-result-7.json")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(dir, "frostline-text-result-7.json")); err != nil {
		t.Fatal(err)
	}
	fr := fdPath(pinDir(t, dir)) // the control server names its pinned directory this way

	pruneAt(fr, "text", 95) // not a 32nd command: nothing goes
	if _, err := os.Lstat(filepath.Join(dir, "frostline-text-result-1.json")); err != nil {
		t.Fatalf("a command between prunes removed files: %v", err)
	}
	pruneAt(fr, "text", 96)
	pruneAt(fr, "plan", 96)
	for k := 1; k <= 96; k++ {
		for _, f := range consumedForms {
			_, err := os.Lstat(filepath.Join(dir, fmt.Sprintf(f, k)))
			if gone := os.IsNotExist(err); gone != (k < 96-64) {
				t.Fatalf("%s: gone %v (err %v)", fmt.Sprintf(f, k), gone, err)
			}
		}
	}
	for _, name := range kept {
		if _, err := os.Lstat(filepath.Join(dir, name)); err != nil {
			t.Fatalf("%s was removed: %v", name, err)
		}
	}
	if body, err := os.ReadFile(outside); err != nil || string(body) != "host" { //nolint:gosec // a test file
		t.Fatalf("the link was followed: %q %v", body, err)
	}
}

// SEC-2957 F1/F2: the guest renames its frames folder away and puts a link to a host folder at its path. The prune reaches the
// pinned (moved) folder through its descriptor and nothing through the link; a plain path, which a naive prune would resolve
// (MEASURED: 30/30 host names gone), prunes nothing.
func TestPruneMailboxNeverReachesThroughASwappedFolder(t *testing.T) {
	root := t.TempDir()
	frames, host := filepath.Join(root, "frames"), filepath.Join(root, "host")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(host, 0o700); err != nil {
		t.Fatal(err)
	}
	pinned := putConsumed(t, frames, 1, 10)
	outside := putConsumed(t, host, 1, 10)
	fd := pinDir(t, frames)
	moved := frames + ".moved"
	if err := os.Rename(frames, moved); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(host, frames); err != nil {
		t.Fatal(err)
	}

	pruneAt(frames, "text", 96) // a path, not the pinned descriptor's name: refused
	pruneAt(frames, "plan", 96)
	if gone := missing(outside); len(gone) > 0 {
		t.Fatalf("a prune by path followed the link at the swapped folder: %d host names gone (%s)", len(gone), gone[0])
	}
	pruneAt(fdPath(fd), "text", 96)
	pruneAt(fdPath(fd), "plan", 96)
	if gone := missing(outside); len(gone) > 0 {
		t.Fatalf("the prune reached the host folder: %d names gone (%s)", len(gone), gone[0])
	}
	for i := range pinned {
		pinned[i] = filepath.Join(moved, filepath.Base(pinned[i]))
	}
	if left := len(pinned) - len(missing(pinned)); left != 0 {
		t.Fatalf("the pinned folder kept %d consumed names", left)
	}
}
