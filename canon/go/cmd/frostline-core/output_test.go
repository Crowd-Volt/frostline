package main

import (
	"frostline/adapters/workspace/workspacetest"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/domain/principal"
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

// A second call is admitted beside the caller's first (their calls run side by side); it is refused before staging only when its
// room added to the caller's other calls would pass the caller's share, and then the refusal names those calls.
func TestArchiveQuotaRefusesACallThatPassesTheShareBeforeStaging(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	path := filepath.Join(state, "snapshot.tar")
	must(t, os.WriteFile(path, []byte("archive"), 0o600))
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	bridge := &legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state, Wrapper: "/bin/true"}}
	bridge.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	const uid uint32 = 1000
	other := archiveUsage{bytes: archiveUIDBytes - 4096, inodes: 100}
	bridge.archives.held = other
	bridge.archives.book.Add(uid, other) // the caller's other call holds all of its share but one block
	var stderr strings.Builder
	call := &service.Request{Verb: "app add", Stderr: &stderr, Stdout: io.Discard, InputFile: input, InputKind: wire.FDInDir}
	call.Principal.UID = uid
	call.Args, err = service.NativeDecoders(catalog())["app add"]([]byte(`{"source":"/caller/Tree"}`))
	must(t, err)
	out := bridge.Run(t.Context(), call)
	if out.Started || out.Code != 125 || !strings.Contains(stderr.String(), "your other call in progress") || strings.Contains(stderr.String(), "quota is busy") {
		t.Fatalf("a call past the share: %+v, stderr %q", out, stderr.String())
	}
	if bridge.archives.book.Count(uid) != 1 || bridge.archives.held != other {
		t.Fatalf("the refused call left a hold: %+v, %d holds", bridge.archives.held, bridge.archives.book.Count(uid))
	}
}

func TestStaticBundleStagingReservesBeforeWritesAndCleansOnExit(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	script := filepath.Join(state, "wrapper")
	must(t, writeExec(script, []byte(`#!/bin/sh
set -eu
case "$FROSTLINE_CORE_IO_DIR" in */core-io/archive-*) ;; *) exit 10;; esac
test "$(stat -c %a "$FROSTLINE_CORE_IO_DIR")" = 700
test "$(cat "$FROSTLINE_CORE_IO_DIR/source.tar")" = archive
test "$1" = app
test "$2" = add
test "$3" = /caller/Tree
if test "${FIXTURE_KILL:-}" = 1; then kill -KILL $$; fi
`), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test wrapper
	source := filepath.Join(state, "fixture.tar")
	must(t, os.WriteFile(source, []byte("archive"), 0o600))
	free := archiveUsage{bytes: 64 << 30, inodes: 1_000_000}
	b := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state, Wrapper: script}, archives: archiveBudget{
		probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil },
	}}
	args, err := service.NativeDecoders(catalog())["app add"]([]byte(`{"source":"/caller/Tree"}`))
	must(t, err)
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: 1000, Account: "alice"}}, Verb: "app add", InputKind: wire.FDInDir, Args: args, Stdout: io.Discard, Stderr: io.Discard}
	if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
		t.Fatalf("missing archive spawned wrapper: %+v", outcome)
	}
	input, err := os.Open(source) //nolint:gosec // private test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	c.InputFile = input
	free.bytes = archiveDiskFloor // the volume has no room beyond its floor
	if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
		t.Fatalf("exhausted quota spawned wrapper: %+v", outcome)
	}
	if _, statErr := os.Stat(filepath.Join(state, "core-io")); !os.IsNotExist(statErr) {
		t.Fatalf("quota refusal created a private staging root: %v", statErr)
	}
	free.bytes = 64 << 30
	hold := take(t)(b.archives.reserve(t.Context(), state, "alice", 1000, 7, -1)) // the caller's other call does not stop this one
	defer b.archives.release(hold)

	for _, test := range []struct {
		kill string
		code int
	}{{"", 0}, {"1", 137}} {
		c.Env = map[string]string{"FIXTURE_KILL": test.kill}
		if outcome := b.Run(t.Context(), c); outcome.Code != test.code || !outcome.Started {
			t.Fatalf("kill=%q: %+v", test.kill, outcome)
		}
		entries, listErr := os.ReadDir(filepath.Join(state, "core-io"))
		if listErr != nil || len(entries) != 0 {
			t.Fatalf("staging not cleaned: entries=%v error=%v", entries, listErr)
		}
		if b.archives.book.Count(1000) != 1 {
			t.Fatalf("kill=%q: the call ended with %d holds of the caller, want the other call's one", test.kill, b.archives.book.Count(1000))
		}
	}
}

func TestLocalArchivesReserveAndCleanUp(t *testing.T) {
	t.Parallel()
	for _, verb := range []string{"app add"} {
		t.Run(verb, func(t *testing.T) {
			state := t.TempDir()
			script := filepath.Join(state, "wrapper")
			must(t, writeExec(script, []byte(`#!/bin/sh
set -eu
test "$(stat -c %a "$FROSTLINE_CORE_IO_DIR")" = 700
test "$(cat "$FROSTLINE_CORE_IO_DIR/source.tar")" = archive
`), 0o600))
			must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test wrapper
			path := filepath.Join(state, "app.tar")
			must(t, os.WriteFile(path, []byte("archive"), 0o600))
			input, err := os.Open(path) //nolint:gosec // private test fixture
			must(t, err)
			defer func() { _ = input.Close() }()
			args, err := service.NativeDecoders(catalog())[verb]([]byte(`{"source":"/caller/Tree"}`))
			must(t, err)
			const uid = 1000
			free := archiveUsage{bytes: archiveDiskFloor, inodes: 1_000_000} // no room beyond the floor
			b := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state, Wrapper: script}, archives: archiveBudget{
				probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil },
			}}
			c := &service.Request{
				Caller:    service.Caller{Principal: principal.Principal{UID: uid, Account: "alice"}},
				Verb:      wire.VerbName(verb),
				Args:      args,
				InputFile: input,
				InputKind: wire.FDInDir,
				Stdout:    io.Discard,
				Stderr:    io.Discard,
			}
			if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
				t.Fatalf("quota refusal crossed staging: %+v", outcome)
			}
			if _, statErr := os.Stat(filepath.Join(state, "core-io")); !os.IsNotExist(statErr) {
				t.Fatalf("quota refusal created a staging root: %v", statErr)
			}
			free.bytes = 64 << 30
			// Another call of the caller holds room while this one stages: both run.
			hold := take(t)(b.archives.reserve(t.Context(), state, "alice", uid, 7, -1))
			if outcome := b.Run(t.Context(), c); outcome.Code != 0 || !outcome.Started {
				t.Fatalf("launch bridge did not stage archive beside another call: %+v", outcome)
			}
			if _, live := b.archives.book.Get(hold); !live || b.archives.book.Count(uid) != 1 {
				t.Fatal("the add's end took the other call's hold with it")
			}
			b.archives.release(hold)
			entries, err := os.ReadDir(filepath.Join(state, "core-io"))
			must(t, err)
			if len(entries) != 0 {
				t.Fatalf("launch left staging directories: %v", entries)
			}
			hold = take(t)(b.archives.reserve(t.Context(), state, "alice", uid, 7, -1))
			b.archives.release(hold)
		})
	}
}
