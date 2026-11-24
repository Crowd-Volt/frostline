package main

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/legacy"
	"frostline/api/wire"
	"frostline/service"
)

func TestScreenshotPublishesOnlyThePrivateFile(t *testing.T) {
	state := t.TempDir()
	requested := filepath.Join(state, "member.png")
	script := filepath.Join(state, "wrapper")
	must(t, os.WriteFile(script, []byte(`#!/bin/sh
set -eu
printf png >"$FROSTLINE_CORE_IO_DIR/path.png"
chmod 0644 "$FROSTLINE_CORE_IO_DIR/path.png"
`), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	runner := legacyBridge{r: &legacy.Runner{State: state, Wrapper: script}}
	callArgs, err := service.SchemaDecoders(catalog())["screenshot"]([]byte(`{"path":"` + requested + `"}`))
	must(t, err)
	var got []byte
	var sent wire.Artifact
	c := &service.Call{Verb: "screenshot", Args: callArgs, Stdout: io.Discard, Stderr: io.Discard,
		Artifact: func(frame wire.Artifact, f *os.File) error {
			sent = frame
			got, err = io.ReadAll(f)
			return err
		}}
	if out := runner.Run(t.Context(), c); out.Code != 0 || string(got) != "png" ||
		sent.Name != "path" || sent.Kind != wire.ArtifactFile || sent.Size != 3 || sent.Mode != 0 {
		t.Fatalf("exit %+v, artifact %+v, bytes %q", out, sent, got)
	}
	if _, statErr := os.Lstat(requested); !os.IsNotExist(statErr) {
		t.Fatalf("caller path was accessed: %v", statErr)
	}
	entries, err := os.ReadDir(filepath.Join(state, "core-io"))
	must(t, err)
	if len(entries) != 0 {
		t.Fatalf("private directory retained: %v", entries)
	}
}

func TestScreenshotRefusesSubstitutedOutput(t *testing.T) {
	dir := t.TempDir()
	victim := filepath.Join(dir, "victim")
	must(t, os.WriteFile(victim, []byte("private"), 0o600))
	path := filepath.Join(dir, "path.png")
	c := &service.Call{Artifact: func(wire.Artifact, *os.File) error {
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

func TestScreenshotSizeCapAndFailedPublication(t *testing.T) {
	state := t.TempDir()
	partial := filepath.Join(state, "path.png")
	must(t, os.WriteFile(partial, nil, 0o600))
	must(t, os.Truncate(partial, maxScreenshotBytes+1))
	delivered := false
	publish := func(_ wire.Artifact, _ *os.File) error {
		delivered = true
		return nil
	}
	if err := sendScreenshot(&service.Call{Artifact: publish}, state); err == nil || delivered {
		t.Fatalf("oversize screenshot delivered %v, error %v", delivered, err)
	}
	script := filepath.Join(state, "frostline")
	must(t, os.WriteFile(script, []byte("#!/bin/sh\nprintf partial > \"$FROSTLINE_CORE_IO_DIR/path.png\"\nexit 3\n"), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	runner := legacyBridge{r: &legacy.Runner{State: state, Wrapper: script}}
	args, err := service.SchemaDecoders(catalog())["screenshot"]([]byte(`{"path":"/sample.png"}`))
	must(t, err)
	out := runner.Run(t.Context(), &service.Call{Verb: "screenshot", Args: args, Stdout: io.Discard, Stderr: io.Discard, Artifact: publish})
	if out.Code != 3 || delivered {
		t.Fatalf("failed screenshot delivered %v, outcome %+v", delivered, out)
	}
}

func TestCoreIOSweepRemovesTransientDirs(t *testing.T) {
	state := t.TempDir()
	root := filepath.Join(state, "core-io")
	for _, name := range []string{"shot-stale", "gesture-stale", "other"} {
		must(t, os.MkdirAll(filepath.Join(root, name), 0o700))
	}
	must(t, sweepPrivateIO(state))
	entries, err := os.ReadDir(root)
	must(t, err)
	if len(entries) != 1 || entries[0].Name() != "other" {
		t.Fatalf("unexpected directories after sweep: %v", entries)
	}
}

func TestGestureBridgeRejectsMissingOrInvalidInputBeforeSpawn(t *testing.T) {
	state := t.TempDir()
	path := filepath.Join(state, "gesture.json")
	must(t, os.WriteFile(path, []byte(`[[[0,10,10],[1e9,20,20]]]`), 0o600))
	b := legacyBridge{r: &legacy.Runner{State: state, Wrapper: "/bin/true"}}
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, f := range []*os.File{nil, input} {
		out := b.Run(t.Context(), &service.Call{Verb: "multitouch", Stdout: io.Discard, Stderr: io.Discard, InputFile: f})
		if out.Started || out.Code != 125 {
			t.Fatalf("unsafe gesture reached the wrapper: %+v", out)
		}
	}
}

func TestGestureStagingRestrictsAndClosesTheInput(t *testing.T) {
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
	state := t.TempDir()
	path := filepath.Join(state, "snapshot.tar")
	must(t, os.WriteFile(path, []byte("archive"), 0o600))
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	bridge := &legacyBridge{r: &legacy.Runner{State: state, Wrapper: "/bin/true"}}
	const uid uint32 = 1000
	bridge.archives.active = map[uint32]archiveUsage{uid: {bytes: 1}}
	var stderr strings.Builder
	call := &service.Call{Verb: "add", Stderr: &stderr, Stdout: io.Discard, InputFile: input}
	call.Principal.UID = uid
	call.Args, err = service.SchemaDecoders(catalog())["add"]([]byte(`{"source":"/Demo.app"}`))
	must(t, err)
	out := bridge.Run(t.Context(), call)
	if out.Started || out.Code != 125 || !strings.Contains(stderr.String(), "quota is busy") {
		t.Fatalf("second archive call: %+v, stderr %q", out, stderr.String())
	}
}
