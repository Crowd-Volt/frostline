package main

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

func TestPackRecordingEmitsOnlyRelativeContentAndExecuteBits(t *testing.T) {
	t.Parallel()
	path := t.TempDir()
	summary := filepath.Join(path, "summary.json")
	must(t, os.WriteFile(summary, []byte("{}"), 0o600))
	must(t, os.Chmod(summary, 0o700)) //nolint:gosec // exercise export of the caller's execute bit
	root, err := os.OpenRoot(path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	var archive bytes.Buffer
	if packErr := packRecording(t.Context(), root, &archive); packErr != nil {
		t.Fatal(packErr)
	}
	reader := tar.NewReader(&archive)
	header, err := reader.Next()
	if err != nil || header.Name != "summary.json" || header.Mode != 0o100 {
		t.Fatalf("unexpected tar header %+v: %v", header, err)
	}
	data, err := io.ReadAll(reader)
	if err != nil || string(data) != "{}" {
		t.Fatalf("unexpected contents %q: %v", data, err)
	}
	if err := os.Symlink("summary.json", filepath.Join(path, "link")); err != nil {
		t.Fatal(err)
	}
	if err := packRecording(t.Context(), root, io.Discard); !errors.Is(err, errRecordArtifact) {
		t.Fatalf("symlink accepted: %v", err)
	}
	if err := os.Remove(filepath.Join(path, "link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(path, "summary.json"), filepath.Join(path, "alias")); err != nil {
		t.Fatal(err)
	}
	if err := packRecording(t.Context(), root, io.Discard); !errors.Is(err, errRecordArtifact) {
		t.Fatalf("hard link accepted: %v", err)
	}
}

func TestRecordingTarBudgetIncludesFraming(t *testing.T) {
	t.Parallel()
	root, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	var archive bytes.Buffer
	budget := &recordArchiveBudget{dst: &archive, remaining: 1023}
	if err := packRecording(t.Context(), root, budget); !errors.Is(err, errRecordArtifact) {
		t.Fatalf("oversized tar accepted: %v", err)
	}
}

func TestPackRecordingRejectsInvalidTreeEntries(t *testing.T) {
	t.Parallel()
	for _, kind := range []string{"fifo", "backslash", "depth"} {
		t.Run(kind, func(t *testing.T) {
			path := t.TempDir()
			switch kind {
			case "fifo":
				must(t, syscall.Mkfifo(filepath.Join(path, "pipe"), 0o600))
			case "backslash":
				name := `back\slash`
				must(t, os.WriteFile(filepath.Join(path, name), nil, 0o600))
			case "depth":
				deep := filepath.Join(path, strings.Repeat("d/", 32))
				must(t, os.MkdirAll(deep, 0o700))
				must(t, os.WriteFile(filepath.Join(deep, "entry"), nil, 0o600))
			}
			root, err := os.OpenRoot(path)
			must(t, err)
			defer func() { _ = root.Close() }()
			if err := packRecording(t.Context(), root, io.Discard); !errors.Is(err, errRecordArtifact) {
				t.Fatalf("accepted %s: %v", kind, err)
			}
		})
	}
}

func TestRecordArtifactRequiresReceiver(t *testing.T) {
	t.Parallel()
	if err := (&recordDirectory{}).Send(t.Context(), &service.Request{}); !errors.Is(err, errRecordArtifact) {
		t.Fatalf("accepted missing receiver: %v", err)
	}
}

func TestRecordingTarRefusesTooManyEntries(t *testing.T) {
	t.Parallel()
	root, err := os.OpenRoot(t.TempDir())
	must(t, err)
	defer func() { _ = root.Close() }()
	for i := range maxRecordEntries + 1 {
		must(t, root.WriteFile(strconv.Itoa(i), nil, 0o600))
	}
	if packErr := packRecording(t.Context(), root, io.Discard); !errors.Is(packErr, errRecordArtifact) {
		t.Fatalf("unbounded entry count was accepted: %v", packErr)
	}
}

func TestAClientThatKeepsThePipeWithoutReadingCancelsCleanly(t *testing.T) {
	t.Parallel()
	input, err := os.CreateTemp(t.TempDir(), "tar")
	must(t, err)
	defer func() { _ = input.Close() }()
	const size = 1 << 20
	must(t, input.Truncate(size))
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	held := make(chan *os.File, 1)
	c := &service.Request{Artifact: func(_ wire.Artifact, pipe *os.File) error {
		fd, dupErr := syscall.Dup(int(pipe.Fd()))
		if dupErr != nil {
			return dupErr
		}
		held <- os.NewFile(uintptr(fd), "client-held-artifact")
		return nil
	}}
	done := make(chan error, 1)
	go func() { done <- streamRecording(ctx, c, input, size) }()
	var reader *os.File
	select {
	case reader = <-held:
	case earlyErr := <-done:
		t.Fatalf("record pipe was not sent: %v", earlyErr)
	}
	if reader == nil {
		t.Fatal("no artifact descriptor")
	}
	defer func() { _ = reader.Close() }()
	cancel()
	select {
	case result := <-done:
		if result == nil {
			t.Fatal("unread recording was treated as completely delivered")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("cancelled writer remained blocked by a retained reader")
	}
}

// A take begins under a staging name and is renamed into place: its folders pack through the root, not by a path the root was opened
// with (the lab's first foreground take failed "lstat .take-stage-*/output/./frames" at the hand-over).
func TestPackRecordingOfAFolderThatWasRenamedAfterItWasOpened(t *testing.T) {
	base := t.TempDir()
	stage := filepath.Join(base, ".take-stage-1")
	must(t, os.MkdirAll(filepath.Join(stage, "output", "frames"), 0o700))
	must(t, os.WriteFile(filepath.Join(stage, "output", "frames", "000001.png"), []byte("x"), 0o600))
	outer, err := os.OpenRoot(stage)
	must(t, err)
	t.Cleanup(func() { _ = outer.Close() })
	output, err := outer.OpenRoot("output")
	must(t, err)
	t.Cleanup(func() { _ = output.Close() })
	must(t, os.Rename(stage, filepath.Join(base, "take-1")))
	var archive bytes.Buffer
	if packErr := packRecording(t.Context(), output, &archive); packErr != nil {
		t.Fatalf("a renamed folder did not pack: %v", packErr)
	}
	names := map[string]bool{}
	reader := tar.NewReader(&archive)
	for {
		header, nextErr := reader.Next()
		if nextErr != nil {
			break
		}
		names[header.Name] = true
	}
	if !names["frames"] || !names["frames/000001.png"] {
		t.Fatalf("packed %v", names)
	}
}
