package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/legacy"
	"frostline/api/local"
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

func TestGestureUsesABoundedPrivateCopy(t *testing.T) {
	t.Parallel()
	sourceDir, work := t.TempDir(), t.TempDir()
	path := filepath.Join(sourceDir, "caller.json")
	must(t, os.WriteFile(path, []byte("original"), 0o600))
	source, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = source.Close() }()
	must(t, stageInput(t.Context(), filepath.Join(work, "path.json"), source, wire.FDInFile, maxGestureBytes))
	must(t, os.WriteFile(path, []byte("changed"), 0o600))
	body, err := os.ReadFile(filepath.Join(work, "path.json")) //nolint:gosec // test fixture
	must(t, err)
	if string(body) != "original" {
		t.Fatalf("private copy changed: %q", body)
	}
	must(t, os.Truncate(path, maxGestureBytes+1))
	if err := stageInput(t.Context(), filepath.Join(t.TempDir(), "path.json"), source, wire.FDInFile, maxGestureBytes); err == nil || !strings.Contains(err.Error(), "size limit") {
		t.Fatalf("oversize gesture: %v", err)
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

func TestGestureBridgeRejectsMissingOrInvalidInputBeforeSpawn(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	path := filepath.Join(state, "gesture.json")
	must(t, os.WriteFile(path, []byte(`[[[0,10,10],[1e9,20,20]]]`), 0o600))
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: "/bin/true"}}
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, f := range []*os.File{nil, input} {
		out := b.Run(t.Context(), &service.Request{Verb: "multitouch", Stdout: io.Discard, Stderr: io.Discard, InputFile: f})
		if out.Started || out.Code != 125 {
			t.Fatalf("unsafe gesture reached the wrapper: %+v", out)
		}
	}
}

func TestGestureStagingRestrictsAndClosesTheInput(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "gesture.json")
	writable, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = writable.Close() }()
	if stageErr := stageInput(t.Context(), filepath.Join(t.TempDir(), "path.json"), writable, wire.FDInFile, maxGestureBytes); stageErr == nil {
		t.Fatal("writable file admitted")
	}
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	_ = stageInput(ctx, filepath.Join(t.TempDir(), "path.json"), input, wire.FDInFile, maxGestureBytes)
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		if _, statErr := input.Stat(); errors.Is(statErr, os.ErrClosed) {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("cancelled input was not closed")
}
func TestArchiveQuotaRefusesASecondCallBeforeStaging(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	path := filepath.Join(state, "snapshot.tar")
	must(t, os.WriteFile(path, []byte("archive"), 0o600))
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: "/bin/true"}}
	const uid uint32 = 1000
	bridge.archives.book.Add(uid, archiveUsage{bytes: 1})
	var stderr strings.Builder
	call := &service.Request{Verb: "up", Stderr: &stderr, Stdout: io.Discard, InputFile: input}
	call.Principal.UID = uid
	call.Args, err = service.SchemaDecoders(catalog())["up"]([]byte(`{"app":"/Demo.app"}`))
	must(t, err)
	out := bridge.Run(t.Context(), call)
	if out.Started || out.Code != 125 || !strings.Contains(stderr.String(), "quota is busy") {
		t.Fatalf("second archive call: %+v, stderr %q", out, stderr.String())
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
test "$1" = test
test "$2" = --target=Suite
test "$3" = --list
test "$4" = /Products/run.xctestrun
if test "${FIXTURE_KILL:-}" = 1; then kill -KILL $$; fi
`), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test wrapper
	source := filepath.Join(state, "fixture.tar")
	must(t, os.WriteFile(source, []byte("archive"), 0o600))
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: script}, archives: archiveBudget{
		probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 64 << 30, inodes: 1_000_000}, 4096, nil
		},
	}}
	args, err := service.SchemaDecoders(catalog())["test"]([]byte(`{"target":"/Products/run.xctestrun","list":true,"target_name":"Suite"}`))
	must(t, err)
	c := &service.Request{Verb: "test", Args: args, Principal: local.Principal{UID: 1000, Account: "alice"}, Stdout: io.Discard, Stderr: io.Discard}
	if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
		t.Fatalf("missing archive spawned wrapper: %+v", outcome)
	}
	input, err := os.Open(source) //nolint:gosec // private test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	c.InputFile = input
	hold := take(t)(b.archives.reserve(t.Context(), state, "alice", 1000, 7))
	if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
		t.Fatalf("exhausted quota spawned wrapper: %+v", outcome)
	}
	if _, statErr := os.Stat(filepath.Join(state, "core-io")); !os.IsNotExist(statErr) {
		t.Fatalf("quota refusal created a private staging root: %v", statErr)
	}
	b.archives.release(hold)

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
		hold := take(t)(b.archives.reserve(t.Context(), state, "alice", 1000, 7))
		b.archives.release(hold)
	}
}

func TestPushStorageFailuresConcealPrivatePaths(t *testing.T) {
	t.Parallel()
	var output bytes.Buffer
	c := &service.Request{Verb: "push-file", Stderr: &output}
	path := "/private/core-io/archive-abc/app/Info.plist"
	artifactFailure(c, false, &os.PathError{Op: "open", Path: path, Err: os.ErrPermission})
	if strings.Contains(output.String(), path) || !strings.Contains(output.String(), "private storage") {
		t.Fatalf("unsafe failure message: %q", output.String())
	}
}

func TestLocalAppLaunchArchivesReserveAndCleanUp(t *testing.T) {
	t.Parallel()
	for _, verb := range []string{"up", "relaunch"} {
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
			args, err := service.SchemaDecoders(catalog())[verb]([]byte(`{"app":"/caller/Demo.app"}`))
			must(t, err)
			const uid = 1000
			b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: script}, archives: archiveBudget{
				probe: func(string) (archiveUsage, uint64, error) {
					return archiveUsage{bytes: 64 << 30, inodes: 1_000_000}, 4096, nil
				},
			}}
			c := &service.Request{Verb: wire.VerbName(verb), Args: args, InputFile: input, InputKind: wire.FDInDir,
				Principal: local.Principal{UID: uid, Account: "alice"}, Stdout: io.Discard, Stderr: io.Discard}
			hold := take(t)(b.archives.reserve(t.Context(), state, "alice", uid, 7))
			if outcome := b.Run(t.Context(), c); outcome.Code == 0 || outcome.Started {
				t.Fatalf("quota refusal crossed staging: %+v", outcome)
			}
			if _, statErr := os.Stat(filepath.Join(state, "core-io")); !os.IsNotExist(statErr) {
				t.Fatalf("quota refusal created a staging root: %v", statErr)
			}
			b.archives.release(hold)
			if outcome := b.Run(t.Context(), c); outcome.Code != 0 || !outcome.Started {
				t.Fatalf("launch bridge did not stage archive: %+v", outcome)
			}
			entries, err := os.ReadDir(filepath.Join(state, "core-io"))
			must(t, err)
			if len(entries) != 0 {
				t.Fatalf("launch left staging directories: %v", entries)
			}
			hold = take(t)(b.archives.reserve(t.Context(), state, "alice", uid, 7))
			b.archives.release(hold)
		})
	}
}
