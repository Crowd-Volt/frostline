package callerio_test

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/schema"
)

func TestSnapshotKeepsPrivateFilesLocal(t *testing.T) {
	home := t.TempDir()
	folder := filepath.Join(home, "input")
	if err := os.Mkdir(folder, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(folder, "private"), []byte("private"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(folder, "input"), []byte("input"), 0o400); err != nil {
		t.Fatal(err)
	}
	if file, err := callerio.Snapshot(t.Context(), home, home, true); err == nil {
		_ = file.Close()
		t.Fatal("snapshot accepted caller home")
	}
	fd, err := callerio.Snapshot(t.Context(), folder, home, true)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	if checkErr := wire.CheckFD(wire.FDInDir, fd); checkErr != nil {
		t.Fatal(checkErr)
	}
	reader := tar.NewReader(fd)
	header, err := reader.Next()
	if err != nil {
		t.Fatal(err)
	}
	if header.Name != "input" {
		t.Fatalf("first entry is %q", header.Name)
	}
	if _, endErr := reader.Next(); !errors.Is(endErr, io.EOF) {
		t.Fatalf("archive contains more than the visible file: %v", endErr)
	}
}

func TestWriteFileRefusesSymlinkedParents(t *testing.T) {
	root, resolveErr := filepath.EvalSymlinks(t.TempDir())
	if resolveErr != nil {
		t.Fatal(resolveErr)
	}
	target := t.TempDir()
	if err := os.Symlink(target, filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	fd, err := os.CreateTemp(t.TempDir(), "artifact")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	if writeErr := callerio.WriteFile(t.Context(), filepath.Join(root, "link", "result"), fd, 0, 0o600); writeErr == nil {
		t.Fatal("publication followed symlink")
	}
	if !isMissing(filepath.Join(target, "result")) {
		t.Fatal("publication created a file through a symlink")
	}
	if writeErr := callerio.WriteFile(t.Context(), filepath.Join(root, "result"), fd, 0, 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
}

func isMissing(path string) bool {
	_, err := os.Lstat(path)
	return errors.Is(err, os.ErrNotExist)
}

func TestSnapshotKeepsInTreeLinksAndSingleUserFiles(t *testing.T) {
	folder := t.TempDir()
	if err := os.WriteFile(filepath.Join(folder, "data"), []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	made := time.Date(2025, 12, 17, 9, 30, 12, 500, time.UTC)
	if err := os.Chtimes(filepath.Join(folder, "data"), made, made); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("data", filepath.Join(folder, "link")); err != nil {
		t.Fatal(err)
	}
	fd, err := callerio.Snapshot(t.Context(), folder, folder, false)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	reader := tar.NewReader(fd)
	data, err := reader.Next()
	if err != nil || data == nil || data.Name != "data" {
		t.Fatalf("private file missing from single-user archive: %v, %v", data, err)
	}
	if !data.ModTime.Equal(made.Truncate(time.Second)) || len(data.PAXRecords) != 0 {
		t.Fatalf("the file is of %v, the archive says %v, records %v", made, data.ModTime, data.PAXRecords)
	}
	link, err := reader.Next()
	if err != nil || link == nil || link.Typeflag != tar.TypeSymlink || link.Linkname != "data" {
		t.Fatalf("symlink missing from archive: %v, %v", link, err)
	}
}

func TestPrepareRecordingRefusesLinkedDestination(t *testing.T) {
	parent, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	take := filepath.Join(parent, "owned-take")
	if err := os.Mkdir(take, 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(parent, "shared-take")
	if err := os.Symlink(take, link); err != nil {
		t.Fatal(err)
	}
	grammar := &schema.Grammar{
		Arguments: []*schema.Argument{{Name: "path", IOKind: schema.DeferredOutDir}},
	}
	for _, path := range []string{link, filepath.Join(link, "child")} {
		raw, err := json.Marshal(path)
		if err != nil {
			t.Fatal(err)
		}
		transfer, err := callerio.Prepare(t.Context(), grammar, schema.RawArgs{"path": raw}, "", false)
		if err == nil {
			transfer.Close()
			t.Fatalf("accepted linked recording path %q", path)
		}
	}
}

func TestWriteDirKeepsApplyingAfterEntryFails(t *testing.T) {
	path, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if mkdirErr := os.Mkdir(filepath.Join(path, "occupied"), 0o700); mkdirErr != nil {
		t.Fatal(mkdirErr)
	}
	fd, err := os.CreateTemp(t.TempDir(), "artifact")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	writer := tar.NewWriter(fd)
	for _, name := range []string{"occupied", "published"} {
		if headerErr := writer.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Typeflag: tar.TypeReg, Size: 0}); headerErr != nil {
			t.Fatal(headerErr)
		}
	}
	if closeErr := writer.Close(); closeErr != nil {
		t.Fatal(closeErr)
	}
	stat, err := fd.Stat()
	if err != nil {
		t.Fatal(err)
	}
	if writeErr := callerio.WriteDir(t.Context(), path, fd, stat.Size()); writeErr == nil {
		t.Fatal("expected publication to report the occupied directory")
	}
	if _, statErr := os.Stat(filepath.Join(path, "published")); statErr != nil {
		t.Fatalf("later entry not published: %v", statErr)
	}
}

func TestPrepareLocalAppLaunchAndRegistryName(t *testing.T) {
	home := t.TempDir()
	app := filepath.Join(home, "Demo.app")
	if err := os.Mkdir(app, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "Info.plist"), []byte("fixture"), 0o400); err != nil {
		t.Fatal(err)
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		verb string
		slot wire.SlotName
		path string
	}{
		"up positional": {verb: "up", slot: "target", path: "~/Demo.app"},
		"up option":     {verb: "up", slot: "app", path: "~/Demo.app"},
		"relaunch":      {verb: "relaunch", slot: "app", path: "~/Demo.app"},
		"registry":      {verb: "up", slot: "target", path: "alice/Demo"},
	} {
		t.Run(name, func(t *testing.T) {
			raw, marshalErr := json.Marshal(tc.path)
			if marshalErr != nil {
				t.Fatal(marshalErr)
			}
			args := schema.RawArgs{string(tc.slot): raw}
			transfer, prepErr := callerio.Prepare(t.Context(), catalog.Parser(tc.verb), args, home, true)
			if prepErr != nil {
				t.Fatal(prepErr)
			}
			defer transfer.Close()
			if name == "registry" {
				if len(transfer.Files) != 0 || len(transfer.Specs) != 0 || string(args[string(tc.slot)]) != string(raw) {
					t.Fatal("registry name was treated as a local app")
				}
				return
			}
			if len(transfer.Files) != 1 || len(transfer.Specs) != 1 ||
				transfer.Specs[0] != (wire.FDSpec{Name: tc.slot, Kind: wire.FDInDir}) {
				t.Fatalf("unexpected app transfer specs: %+v", transfer.Specs)
			}
			header, readErr := tar.NewReader(transfer.Files[0]).Next()
			if readErr != nil || header.Name != "Info.plist" {
				t.Fatalf("staged app archive header = %v, err = %v", header, readErr)
			}
		})
	}
}

// In an app's own build folder lies its program, which has the app's name: the word is still the app's name. Any other file is
// refused here, in words that say what to pass.
func TestAFileOfAnAppsNameIsNotTheApp(t *testing.T) {
	here := t.TempDir()
	t.Chdir(here)
	for _, name := range []string{"Meadow", "Meadow.zip", "build/Meadow"} {
		if err := os.MkdirAll(filepath.Dir(filepath.Join(here, name)), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(here, name), []byte("program"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ verb, slot string }{{"up", "target"}, {"relaunch", "app"}, {"test flow", "app"}} {
		args := schema.RawArgs{c.slot: json.RawMessage(`"Meadow"`)}
		transfer, err := callerio.Prepare(t.Context(), catalog.Parser(c.verb), args, here, true)
		if err != nil {
			t.Fatalf("%s: %v", c.verb, err)
		}
		if len(transfer.Files) != 0 || string(args[c.slot]) != `"Meadow"` {
			t.Errorf("%s took the file for the app: %s, %d files", c.verb, args[c.slot], len(transfer.Files))
		}
		transfer.Close()
	}
	for _, path := range []string{"Meadow.zip", "build/Meadow", "./Meadow"} {
		raw, _ := json.Marshal(path)
		_, err := callerio.Prepare(t.Context(), catalog.Parser("up"), schema.RawArgs{"target": raw}, here, true)
		if err == nil || !strings.HasPrefix(err.Error(), path+" is a file, not an app folder: ") {
			t.Errorf("%s: %v", path, err)
		}
	}
}

// A recording is written on the box and handed over when it ends: a folder the caller could not publish it into is refused
// before the take starts, in words that say paths are on the machine that runs frostline (S1, eval run 1).
func TestARecordingFolderThatCannotBeMadeIsRefusedBeforeTheTake(t *testing.T) {
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "ro"), 0o555); err != nil { //nolint:gosec // a read-only folder is the case under test
		t.Fatal(err)
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	grammar := catalog.Parser("record")
	call := func(out string, extra ...string) error {
		raw := map[string]any{"out": out}
		for _, name := range extra {
			raw[name] = true
		}
		args := schema.RawArgs{}
		for k, v := range raw {
			b, _ := json.Marshal(v)
			args[k] = b
		}
		transfer, prepErr := callerio.Prepare(t.Context(), grammar, args, "", false)
		if transfer != nil {
			transfer.Close()
		}
		return prepErr
	}
	if err := call(filepath.Join(root, "new", "take")); err != nil {
		t.Fatalf("a folder under one the caller can write: %v", err)
	}
	if err := call(root); err != nil {
		t.Fatalf("an existing folder: %v", err)
	}
	if err := call(filepath.Join(root, "file")); err != nil {
		t.Fatalf("a name under a writable folder: %v", err)
	}
	if os.Geteuid() != 0 {
		for _, out := range []string{filepath.Join(root, "ro", "sub", "take"), "/Users/nobody/Desktop/take"} {
			err := call(out)
			if err == nil || !strings.Contains(err.Error(), "Paths are on the machine that runs frostline") || strings.Contains(err.Error(), "Errno") {
				t.Fatalf("%s: %v", out, err)
			}
		}
	}
	if err := call("/Users/nobody/Desktop/take", "status"); err != nil {
		t.Fatalf("a status reads nothing there: %v", err)
	}
}
