package main

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/legacy"
	"frostline/service"
)

func TestSecondArchiveCannotCrossFloorBeforeQuarantine(t *testing.T) {
	state := t.TempDir()
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state}}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + 300000, inodes: archiveInodeFloor + 1000}, 4096, nil
	}
	// A separate authenticated UID has an outstanding reservation.
	must(t, b.archives.reserve(t.Context(), state, "alice", 1000, 512))
	defer b.archives.release(1000)
	path := filepath.Join(t.TempDir(), "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	var stderr strings.Builder
	c := archiveTestCall(t, source, io.Discard, &stderr)
	c.Principal.UID = 1001
	c.Principal.Account = "bob"
	out := b.Run(t.Context(), c)
	if out.Started || out.Code != 125 || !strings.Contains(stderr.String(), errArchiveSpace.Error()) {
		t.Fatalf("second upload was not refused at admission: %+v %q", out, stderr.String())
	}
	if _, inspectErr := os.Lstat(filepath.Join(state, "core-io")); !errors.Is(inspectErr, os.ErrNotExist) {
		t.Fatalf("second upload wrote to staging: %v", inspectErr)
	}
}

func TestArchiveInstalledAppsCountAgainstCaller(t *testing.T) {
	state := t.TempDir()
	dir := filepath.Join(state, "apps", "alice", "Existing.app")
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, archiveUIDBytes))
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	if err := b.reserve(t.Context(), state, "alice", 1000, 512); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("installed app wasn't charged: %v", err)
	}
}

func archiveTestCall(t *testing.T, input *os.File, stdout, stderr io.Writer) *service.Call {
	t.Helper()
	args, err := service.SchemaDecoders(catalog())["add"]([]byte(`{"source":"/Sample.app"}`))
	must(t, err)
	return &service.Call{Verb: "add", InputFile: input, Stdout: stdout, Stderr: stderr, Args: args}
}

func TestKilledInstallerLeavesNoCallStaging(t *testing.T) {
	state := t.TempDir()
	script := filepath.Join(state, "frostline")
	body := "#!/bin/sh\nmkdir -p \"$FROSTLINE_CORE_IO_DIR/install\"\n" +
		"echo partial > \"$FROSTLINE_CORE_IO_DIR/install/unfinished\"\n" +
		"kill -KILL $$\n"
	must(t, os.WriteFile(script, []byte(body), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: script}}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	path := filepath.Join(state, "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	c := archiveTestCall(t, source, io.Discard, io.Discard)
	c.Principal.UID = 1000
	if out := b.Run(t.Context(), c); !out.Started || out.Code != 137 {
		t.Fatalf("installer did not die after writing scratch: %+v", out)
	}
	dir, err := os.ReadDir(filepath.Join(state, "core-io"))
	must(t, err)
	if len(dir) != 0 {
		t.Fatalf("killed installer left scratch: %v", dir)
	}
	must(t, b.archives.reserve(t.Context(), state, "alice", c.Principal.UID, 512))
	b.archives.release(c.Principal.UID)
}
