//go:build unix

package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// Two copies of one app that share a file (hard links, as the app store makes them) count its bytes and its inode once.
func TestAFileWithTwoNamesCountsOnce(t *testing.T) {
	root := t.TempDir()
	for _, app := range []string{"a.app", "b.app"} {
		if err := os.Mkdir(filepath.Join(root, app), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	big := make([]byte, 10000)
	if err := os.WriteFile(filepath.Join(root, "a.app", "bin"), big, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(root, "a.app", "bin"), filepath.Join(root, "b.app", "bin")); err != nil {
		t.Fatal(err)
	}
	limit := TreeUsage{Bytes: 1 << 40, Inodes: 1 << 20}
	_, total, err := WalkUsage(t.Context(), root, "", 4096, limit, errors.New("over"), filepath.WalkDir)
	if err != nil {
		t.Fatal(err)
	}
	// the root, two app folders and one file: four blocks and inodes, and the file's bytes once
	if want := (TreeUsage{Bytes: 4*4096 + 10000, Inodes: 4}); total != want {
		t.Fatalf("usage %+v, want %+v", total, want)
	}
}
