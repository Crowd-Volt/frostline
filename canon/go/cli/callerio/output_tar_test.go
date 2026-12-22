package callerio

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/schema"
)

func outputArchive(t *testing.T, entries ...tar.Header) (*os.File, int64) {
	t.Helper()
	file, err := os.CreateTemp(t.TempDir(), "out")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	writer := tar.NewWriter(file)
	for i := range entries {
		entry := &entries[i]
		if headerErr := writer.WriteHeader(entry); headerErr != nil {
			t.Fatal(headerErr)
		}
		if _, writeErr := writer.Write([]byte(strings.Repeat("x", int(entry.Size)))); writeErr != nil {
			t.Fatal(writeErr)
		}
	}
	if closeErr := writer.Close(); closeErr != nil {
		t.Fatal(closeErr)
	}
	size, err := file.Seek(0, io.SeekCurrent)
	if err != nil {
		t.Fatal(err)
	}
	return file, size
}

func TestArtifactExtractedByteLimit(t *testing.T) {
	file, size := outputArchive(t,
		tar.Header{Name: "one", Size: 4},
		tar.Header{Name: "two", Size: 4},
	)
	_, _, err := planArchive(t.Context(), file, size, 7, false)
	if !errors.Is(err, errArtifactSize) {
		t.Fatalf("wanted extracted byte limit error, got %v", err)
	}
}

func TestArtifactTarFraming(t *testing.T) {
	for _, test := range []struct {
		edit func(*testing.T, *os.File, int64) int64
		name string
	}{
		{name: "short end", edit: func(t *testing.T, file *os.File, size int64) int64 {
			size -= tarBlock
			if err := file.Truncate(size); err != nil {
				t.Fatal(err)
			}
			return size
		}},
		{name: "trailing data", edit: func(t *testing.T, file *os.File, size int64) int64 {
			if _, err := file.WriteAt([]byte("x"), size); err != nil {
				t.Fatal(err)
			}
			return size + 1
		}},
	} {
		t.Run(test.name, func(t *testing.T) {
			file, size := outputArchive(t, tar.Header{Name: "one", Size: 4})
			size = test.edit(t, file, size)
			if err := checkTarFraming(t.Context(), file, size); !errors.Is(err, errTarFraming) {
				t.Fatalf("wanted tar framing error, got %v", err)
			}
		})
	}
}

func TestArtifactTarHeaderLimit(t *testing.T) {
	file, size := outputArchive(t, tar.Header{
		Name: "one", Format: tar.FormatPAX,
		PAXRecords: map[string]string{"comment": strings.Repeat("x", 64<<10)},
	})
	if err := checkTarFraming(t.Context(), file, size); !errors.Is(err, errTarFraming) {
		t.Fatalf("wanted extended header limit error, got %v", err)
	}
}

func TestArtifactTarRejectsSparseMetadata(t *testing.T) {
	if plainPAX([]byte("26 GNU.sparse.realsize=10\n")) {
		t.Fatal("accepted sparse metadata")
	}
	if !plainPAX([]byte("13 comment=x\n")) {
		t.Fatal("rejected ordinary metadata")
	}
}

func TestArtifactValidatesBeforePublishing(t *testing.T) {
	for _, test := range []struct {
		name    string
		entries []tar.Header
	}{
		{"invalid path", []tar.Header{{Name: "tree/../bad"}}},
		{"cyclic link graph", []tar.Header{
			{Name: "a", Typeflag: tar.TypeSymlink, Linkname: "b"},
			{Name: "b", Typeflag: tar.TypeSymlink, Linkname: "a"},
		}},
	} {
		t.Run(test.name, func(t *testing.T) {
			path, err := filepath.EvalSymlinks(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			file, size := outputArchive(t, append([]tar.Header{{Name: "valid", Size: 4}}, test.entries...)...)
			if publishErr := WriteDir(t.Context(), path, file, size); !errors.Is(publishErr, errArtifactPath) {
				t.Fatalf("wanted archive path error, got %v", publishErr)
			}
			contents, err := os.ReadDir(path)
			if err != nil || len(contents) != 0 {
				t.Fatalf("malformed archive published entries: %v (%v)", contents, err)
			}
		})
	}
}

func TestArtifactPublishesLocalLinksOnlyForGeneralOutput(t *testing.T) {
	path, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	file, size := outputArchive(t,
		tar.Header{Name: "first", Typeflag: tar.TypeSymlink, Linkname: "second"},
		tar.Header{Name: "second", Typeflag: tar.TypeSymlink, Linkname: "data"},
		tar.Header{Name: "data", Size: 4},
	)
	if publishErr := writeDir(t.Context(), path, file, size, false, nil); !errors.Is(publishErr, errTarFraming) {
		t.Fatalf("wanted recording archive refusal, got %v", publishErr)
	}
	if publishErr := WriteDir(t.Context(), path, file, size); publishErr != nil {
		t.Fatal(publishErr)
	}
	data, err := os.ReadFile(filepath.Join(path, "first"))
	if err != nil || string(data) != "xxxx" {
		t.Fatalf("valid link chain did not reach its data: %q (%v)", data, err)
	}
}

func TestRecordingPublicationRefusesPathChangedAfterPrepare(t *testing.T) {
	parent, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(parent, "requested")
	raw, err := json.Marshal(target)
	if err != nil {
		t.Fatal(err)
	}
	transfer, err := Prepare(t.Context(), &schema.Grammar{
		Arguments: []*schema.Argument{{Name: "stop", IOKind: schema.DeferredOutDir}},
	}, schema.RawArgs{"stop": raw}, "", false)
	if err != nil {
		t.Fatal(err)
	}
	defer transfer.Close()
	other := filepath.Join(parent, "other")
	if mkdirErr := os.Mkdir(other, 0o700); mkdirErr != nil {
		t.Fatal(mkdirErr)
	}
	if linkErr := os.Symlink(other, target); linkErr != nil {
		t.Fatal(linkErr)
	}
	file, size := outputArchive(t, tar.Header{Name: "data", Size: 4})
	reader := recordingTestPipe(t, io.NewSectionReader(file, 0, size))
	err = transfer.Artifact(t.Context(), wire.Artifact{Name: "stop", Kind: wire.ArtifactDir, Size: size}, reader)
	if !errors.Is(err, errArtifactPath) {
		t.Fatalf("wanted changed recording path refusal, got %v", err)
	}
	if _, err := os.Stat(filepath.Join(other, "data")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("unexpected publication to a different recording directory: %v", err)
	}
}
