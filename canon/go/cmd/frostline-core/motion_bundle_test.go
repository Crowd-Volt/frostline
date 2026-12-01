package main

import (
	"archive/tar"
	"errors"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"testing"

	"frostline/cli/callerio"
	"frostline/schema"
)

// Agent eval 12-01 (task 36): a Code Mode run's `motion stop` writes its export with umask 077, and `d.motion.analyze()` over a context
// then found "no motion export" in a folder that held one: the front's bundle left every owner-only file out. The box assembles
// what the front names, and the tar it reads holds the export's files whoever may read them.
func TestAnOwnerOnlyMotionExportAssemblesToTheTarItsReadersOpen(t *testing.T) {
	old := syscall.Umask(0o077)
	dir := t.TempDir()
	for _, name := range []string{"motion.jsonl", "tree-start.json", "tree-stop.json", "motion-window.json", "summary.json"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(name+"\n"), 0o600); err != nil {
			syscall.Umask(old)
			t.Fatal(err)
		}
	}
	syscall.Umask(old)
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{"action": []byte(`"analyze"`), "dir": []byte(`"` + dir + `"`), "element": []byte(`"Box"`)}
	transfer, err := callerio.PrepareRemote(t.Context(), cat.Parser("motion"), args, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer transfer.Close()
	bundle := transfer.Bundles[0]
	s, _ := testBlobStore(t, 1<<30)
	for _, f := range bundle.Files {
		file, openErr := bundle.Open(t.Context(), f)
		if openErr != nil {
			t.Fatal(openErr)
		}
		data, readErr := io.ReadAll(file)
		_ = file.Close()
		if readErr != nil {
			t.Fatal(readErr)
		}
		putBlob(t, s, 1000, data)
	}
	md := putBlob(t, s, 1000, bundle.Manifest)
	out, _, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil {
		t.Fatal(err)
	}
	file, err := s.open(1000, out)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	var names []string
	reader := tar.NewReader(file)
	for {
		header, nextErr := reader.Next()
		if errors.Is(nextErr, io.EOF) {
			break
		}
		if nextErr != nil {
			t.Fatal(nextErr)
		}
		names = append(names, header.Name)
	}
	sort.Strings(names)
	if got := strings.Join(names, ","); got != "motion-window.json,motion.jsonl,tree-start.json,tree-stop.json" {
		t.Fatalf("the box reads %s from the bundle", got)
	}
}
