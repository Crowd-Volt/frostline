package main

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The digest itself is the store's: canon/stack/tools/tests/test_runtime_walk.py compares the two on one tree.
func TestTreeIdentitySeesEveryKindOfChange(t *testing.T) {
	root := t.TempDir()
	deep := filepath.Join(root, "a", "b")
	if err := os.MkdirAll(deep, 0o755); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(deep, "f")
	if err := os.WriteFile(file, []byte("x"), 0o644); err != nil { //nolint:gosec // a test's file
		t.Fatal(err)
	}
	look := func() string {
		t.Helper()
		digest, _, err := treeIdentity(root, "1")
		if err != nil {
			t.Fatal(err)
		}
		return string(digest)
	}
	last := look()
	if look() != last {
		t.Fatal("a tree that stands still has two identities")
	}
	link := filepath.Join(deep, "l")
	for _, c := range []struct {
		name   string
		change func() error
	}{
		{"bytes of the same length", func() error { return os.WriteFile(file, []byte("y"), 0o644) }}, //nolint:gosec // a test's file
		{"a mode", func() error { return os.Chmod(file, 0o600) }},
		{"a new name", func() error { return os.Symlink("f", link) }},
		{"a hard link", func() error { return os.Link(link, filepath.Join(root, "l2")) }},
		{"a rename", func() error { return os.Rename(file, filepath.Join(deep, "g")) }},
	} {
		time.Sleep(20 * time.Millisecond) // the file system's clock ticks in milliseconds; the store keeps nothing that is that young
		if err := c.change(); err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		now := look()
		if now == last {
			t.Errorf("%s left the identity as it was", c.name)
		}
		last = now
	}
}

func TestTreeIdentityRefusesWhatItCannotAnswerFor(t *testing.T) {
	if _, _, err := treeIdentity(filepath.Join(t.TempDir(), "none"), "1"); err == nil {
		t.Error("a tree that is not there has an identity")
	}
	root := t.TempDir()
	if os.Getuid() != 0 {
		shut := filepath.Join(root, "shut")
		if err := os.Mkdir(shut, 0); err != nil {
			t.Fatal(err)
		}
		if _, _, err := treeIdentity(root, "1"); err == nil {
			t.Error("a folder that cannot be read is passed over")
		}
	}
	var st syscall.Stat_t
	if err := syscall.Lstat(root, &st); err != nil {
		t.Fatal(err)
	}
	line := func(string, *syscall.Stat_t) {}
	if err := os.WriteFile(filepath.Join(root, "f"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := treeFolder(root, "", st.Dev+1, line); err == nil || !strings.Contains(err.Error(), "another file system") {
		t.Errorf("a mount inside the tree: %v", err)
	}
	if code := treeIdentityMain([]string{root}); code != 2 {
		t.Errorf("without a token: %d", code)
	}
}
