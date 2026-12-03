package main

import (
	"os"
	"path/filepath"
	"testing"

	"frostline/api/wire"
	"frostline/service"
)

func TestScreenshotRefusesSubstitutedOutput(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	victim := filepath.Join(dir, "victim")
	must(t, os.WriteFile(victim, []byte("private"), 0o600))
	path := filepath.Join(dir, "path.png")
	c := &service.Request{Artifact: func(wire.Artifact, *os.File) error {
		t.Error("substituted output was published")
		return nil
	}}
	must(t, os.Symlink(victim, path))
	if err := sendScreenshot(c, dir); err == nil {
		t.Error("symlink was accepted")
	}
	must(t, os.Remove(path))
	must(t, os.Link(victim, path))
	if err := sendScreenshot(c, dir); err == nil {
		t.Error("hard link was accepted")
	}
}

func TestScreenshotSizeCap(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	partial := filepath.Join(state, "path.png")
	must(t, os.WriteFile(partial, nil, 0o600))
	must(t, os.Truncate(partial, maxScreenshotBytes+1))
	delivered := false
	publish := func(_ wire.Artifact, _ *os.File) error {
		delivered = true
		return nil
	}
	if err := sendScreenshot(&service.Request{Artifact: publish}, state); err == nil || delivered {
		t.Fatalf("oversize screenshot delivered %v, error %v", delivered, err)
	}
}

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
