package callerio

import (
	"archive/tar"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/schema"
)

func recordingTestPipe(t *testing.T, source io.Reader) *os.File {
	t.Helper()
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = reader.Close() })
	go func() {
		defer func() { _ = writer.Close() }()
		_, _ = io.Copy(writer, source)
	}()
	return reader
}

func TestRecordingPipeValidatesBeforePublication(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	const payload = 128 << 10
	file, size := outputArchive(t, tar.Header{Name: "data", Size: payload})
	link, linkSize := outputArchive(t, tar.Header{Name: "link", Typeflag: tar.TypeSymlink, Linkname: "data"})
	for _, test := range []struct {
		file  *os.File
		want  error
		name  string
		bytes int64
		size  int64
	}{
		{file, nil, "valid", size, size},
		{file, errArtifactSize, "short stream", size - 1, size},
		{file, errArtifactSize, "extra stream byte", size, size - 1},
		{file, errArtifactSize, "oversize declaration", size, MaxTreeBytes + 1},
		{file, errTarFraming, "short tar termination", size - tarBlock, size - tarBlock},
		{link, errTarFraming, "symlink entry", linkSize, linkSize},
	} {
		t.Run(test.name, func(t *testing.T) {
			path := filepath.Join(root, test.name)
			pipe := recordingTestPipe(t, io.NewSectionReader(test.file, 0, test.bytes))
			publishErr := writeRecording(t.Context(), path, pipe, test.size, nil)
			if !errors.Is(publishErr, test.want) {
				t.Fatalf("publication error = %v, want %v", publishErr, test.want)
			}
			if test.want != nil {
				if _, statErr := os.Stat(path); !errors.Is(statErr, os.ErrNotExist) {
					t.Fatalf("invalid recording created a destination: %v", statErr)
				}
				return
			}
			data, readErr := os.ReadFile(filepath.Join(path, "data")) // #nosec G304 -- fixture directory
			if readErr != nil || string(data) != strings.Repeat("x", payload) {
				t.Fatalf("published recording has %d bytes, read error %v", len(data), readErr)
			}
		})
	}
}

func TestRecordingRequiresReadOnlyPipe(t *testing.T) {
	path := t.TempDir()
	file, size := outputArchive(t)
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reader.Close() }()
	defer func() { _ = writer.Close() }()
	for _, source := range []*os.File{file, writer} {
		if publishErr := writeRecording(t.Context(), path, source, size, nil); !errors.Is(publishErr, errRecordingPipe) {
			t.Fatalf("wanted pipe descriptor refusal, got %v", publishErr)
		}
	}
	if publishErr := WriteDir(t.Context(), path, reader, size); !errors.Is(publishErr, errArtifactSize) {
		t.Fatalf("general directory artifact accepted a pipe: %v", publishErr)
	}
}

func TestRecordingPipeReadObservesCancellation(t *testing.T) {
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reader.Close() }()
	defer func() { _ = writer.Close() }()
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	done := make(chan error, 1)
	path := t.TempDir()
	go func() { done <- writeRecording(ctx, path, reader, tarBlock, nil) }()
	select {
	case publishErr := <-done:
		if !errors.Is(publishErr, context.DeadlineExceeded) {
			t.Fatalf("wanted cancellation, got %v", publishErr)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("recording pipe read blocked after cancellation")
	}
}

// A remote call's recording arrives as a file the front downloaded (a local one as a pipe the box passed): both are published, and
// only the pipe is demanded of the box.
func TestARemoteRecordingFromADownloadedFileIsPublished(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	out := filepath.Join(root, "take")
	args := schema.RawArgs{"out": json.RawMessage(strconv.Quote(out))}
	remote, err := PrepareRemote(t.Context(), catalog.Parser("record"), args, root)
	if err != nil {
		t.Fatal(err)
	}
	defer remote.Close()
	file, size := outputArchive(t, tar.Header{Name: "data", Size: 4096})
	frame := wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: size}
	if publishErr := remote.Artifact(t.Context(), frame, file); publishErr != nil {
		t.Fatalf("a downloaded recording was not published: %v", publishErr)
	}
	if info, statErr := os.Stat(filepath.Join(out, "data")); statErr != nil || info.Size() != 4096 {
		t.Fatalf("published %v %v", info, statErr)
	}
	local, err := Prepare(t.Context(), catalog.Parser("record"), schema.RawArgs{"out": json.RawMessage(strconv.Quote(filepath.Join(root, "local")))}, root, false)
	if err != nil {
		t.Fatal(err)
	}
	defer local.Close()
	if publishErr := local.Artifact(t.Context(), frame, file); !errors.Is(publishErr, errRecordingPipe) {
		t.Fatalf("a local recording from a regular file: %v", publishErr)
	}
}
