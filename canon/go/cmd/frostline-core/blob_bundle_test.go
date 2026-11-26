package main

import (
	"encoding/hex"
	"io"
	"os"
	"path/filepath"
	"testing"

	"frostline/cli/callerio"
)

// writeCorpus lays the S1b corpus tree on disk the way a developer's checkout would have it: odd modes the client
// normalises (0664, 0750), a mode-0600 file team mode skips, and the umask undone with chmod.
func writeCorpus(t *testing.T, root string) {
	t.Helper()
	odd := map[string]os.FileMode{"Info.plist": 0o664, "Frameworks/lib.dylib": 0o750}
	for _, e := range corpusTree() {
		path := filepath.Join(root, e.path)
		switch {
		case e.dir:
			if err := os.MkdirAll(path, 0o755); err != nil { //nolint:gosec // G301: a bundle directory is 0755
				t.Fatal(err)
			}
			if err := os.Chmod(path, 0o700|0o055); err != nil {
				t.Fatal(err)
			}
		case e.link != "":
			if err := os.Symlink(e.link, path); err != nil {
				t.Fatal(err)
			}
		default:
			mode := os.FileMode(e.mode) //nolint:gosec // G115: a mode
			if m, ok := odd[e.path]; ok {
				mode = m
			}
			if err := os.WriteFile(path, e.data, 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Chmod(path, mode); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := os.WriteFile(filepath.Join(root, "secret.env"), []byte("TOKEN=1"), 0o600); err != nil {
		t.Fatal(err)
	}
}

// The client's bundle manifest, with the files it names stored as the client would send them, assembles to the very tar
// callerio.Snapshot recorded for the corpus tree (217,600 bytes, corpusSnapshotSHA): a local call and a remote one send
// the same tree, and a private file never leaves the machine.
func TestPrepareBundleAssemblesToTheSnapshotCorpus(t *testing.T) {
	root := t.TempDir()
	writeCorpus(t, root)
	bundle, err := callerio.PrepareBundle(t.Context(), root, "")
	if err != nil {
		t.Fatal(err)
	}
	defer bundle.Close()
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
		if digestOf(data).String() != hex.EncodeToString(f.SHA256[:]) {
			t.Fatalf("%s: the manifest names another digest than the bytes", f.Path)
		}
		putBlob(t, s, 1000, data)
	}
	md := putBlob(t, s, 1000, bundle.Manifest)
	missing, err := s.need(t.Context(), 1000, md)
	if err != nil || len(missing) != 0 {
		t.Fatalf("need after sending every file: %v, %v", missing, err)
	}
	out, size, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil {
		t.Fatal(err)
	}
	if out.String() != corpusSnapshotSHA || size != 217600 {
		t.Fatalf("assembled %s (%d bytes), want the Snapshot corpus %s (217600)", out, size, corpusSnapshotSHA)
	}
}
