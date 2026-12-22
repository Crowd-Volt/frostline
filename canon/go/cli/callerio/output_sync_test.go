package callerio

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
)

// synced writes a recording with two files into path and gives back, in order, what was brought to the disk.
func synced(t *testing.T, path string, refuse string) (names []string, err error) {
	t.Helper()
	source, err := os.CreateTemp(t.TempDir(), "tar")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = source.Close() }()
	w := tar.NewWriter(source)
	for _, name := range []string{"frames/", "frames/0.png", "motion/layers/a.json", "summary.json"} {
		header := &tar.Header{Name: name, Mode: 0o600, Size: 4, Typeflag: tar.TypeReg}
		if strings.HasSuffix(name, "/") {
			header.Typeflag, header.Size, header.Mode = tar.TypeDir, 0, 0o700
		}
		if err = w.WriteHeader(header); err == nil && header.Size != 0 {
			_, err = w.Write([]byte("data"))
		}
		if err != nil {
			t.Fatal(err)
		}
	}
	if err = w.Close(); err != nil {
		t.Fatal(err)
	}
	info, err := source.Stat()
	if err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	transfer := &Transfer{bundles: true, destinations: map[wire.SlotName]*destination{"out": {path: path, kind: wire.ArtifactDir, recording: true}}}
	transfer.disk = func(file *os.File, folder bool) error {
		mu.Lock()
		defer mu.Unlock()
		if st, statErr := file.Stat(); statErr != nil || st.IsDir() != folder {
			t.Errorf("%s as a folder: %t", file.Name(), folder)
		}
		name := filepath.Clean(file.Name())
		names = append(names, name)
		if refuse != "" && strings.HasSuffix(name, refuse) {
			return errors.New("input/output error")
		}
		return toDisk(file, folder)
	}
	err = transfer.Artifact(t.Context(), wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: info.Size()}, source)
	if len(names) >= 3 {
		slices.Sort(names[:3]) // the files go side by side
	}
	return names, err
}

// A recording that the box deletes at this front's word is on the disk first: every file, then every folder that got a name, a folder
// after what it holds, up to the folder that stood before.
func TestARecordingIsOnTheDiskBeforeItIsWritten(t *testing.T) {
	base := t.TempDir()
	path := filepath.Join(base, "new", "take")
	names, err := synced(t, path, "")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"frames/0.png", "motion/layers/a.json", "summary.json", "motion/layers", "motion", "frames", ".", filepath.Join(base, "new"), base}
	for i := range want[:7] {
		want[i] = filepath.Join(path, want[i])
	}
	if !slices.Equal(names, want) {
		t.Errorf("brought to the disk:\n%q, want\n%q", names, want)
	}
	if names, err = synced(t, path, ""); err != nil || !slices.Equal(names, want[:8]) {
		t.Errorf("into a folder that stood: %v, %q", err, names)
	}
	for _, refused := range []string{"0.png", "/motion", "/take", "/new"} {
		if _, err = synced(t, path, refused); err == nil || !strings.Contains(err.Error(), "to the disk: input/output error") {
			t.Errorf("%s is not on the disk: %v", refused, err)
		}
	}
}

// A file that does not sync is an error; a folder on a file system that syncs none is not.
func TestAFolderMayNotSync(t *testing.T) {
	for path, folder := range map[string]bool{"/proc": true, "/proc/version": false} { // Linux answers both with EINVAL
		file, err := os.Open(path) //nolint:gosec // the two paths above
		if err != nil {
			t.Skip("a machine without /proc")
		}
		if err = toDisk(file, folder); (err == nil) != folder {
			t.Errorf("%s: %v", path, err)
		}
		_ = file.Close()
	}
}

// Only a recording that the box named waits for the disk.
func TestANamedRecordingWaitsForTheDisk(t *testing.T) {
	transfer := &Transfer{}
	receipt := Receipt{Transfer: transfer}
	for kind, want := range map[wire.EventKind]bool{"record.other": false, wire.EventTake: true} {
		transfer.disk = nil
		if err := receipt.Event(wire.Event{Kind: kind, Data: json.RawMessage(`{"instance":"one"}`)}); err != nil || (transfer.disk != nil) != want {
			t.Errorf("%s: %v, waits for the disk %t", kind, err, transfer.disk != nil)
		}
	}
}
