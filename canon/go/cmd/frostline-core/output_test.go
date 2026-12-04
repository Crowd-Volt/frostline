package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestCoreIOSweepRemovesTransientDirs(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	root := filepath.Join(state, "core-io")
	for _, name := range []string{"shot-stale", "gesture-stale", "other"} {
		must(t, os.MkdirAll(filepath.Join(root, name), 0o700))
	}
	must(t, sweepPrivateIO(state, nil))
	entries, err := os.ReadDir(root)
	must(t, err)
	if len(entries) != 1 || entries[0].Name() != "other" {
		t.Fatalf("unexpected directories after sweep: %v", entries)
	}
}
