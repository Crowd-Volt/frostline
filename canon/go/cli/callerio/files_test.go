package callerio_test

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"syscall"
	"testing"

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

func TestWriteFileUsesCallerUmaskAndCapsSize(t *testing.T) {
	old := syscall.Umask(0o027)
	defer syscall.Umask(old)
	folder, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	fd, err := os.CreateTemp(folder, "artifact")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	path := filepath.Join(folder, "result")
	if writeErr := callerio.WriteFile(t.Context(), path, fd, 0, 0o100); writeErr != nil {
		t.Fatal(writeErr)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0o750 {
		t.Fatalf("got mode %o, want 750", info.Mode().Perm())
	}
	const tooBig = 4<<30 + 1
	if truncateErr := fd.Truncate(tooBig); truncateErr != nil {
		t.Skipf("sparse file unavailable: %v", truncateErr)
	}
	if writeErr := callerio.WriteFile(t.Context(), path, fd, tooBig, 0o777); writeErr == nil {
		t.Fatal("accepted an oversized artifact")
	}
}

func TestSnapshotKeepsInTreeLinksAndSingleUserFiles(t *testing.T) {
	folder := t.TempDir()
	if err := os.WriteFile(filepath.Join(folder, "data"), []byte("keep"), 0o600); err != nil {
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
