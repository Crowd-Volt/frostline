package callerio_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/schema"
)

type manifestRow struct {
	Mode   *int64 `json:"mode"`
	Size   *int64 `json:"size"`
	Path   string `json:"path"`
	Link   string `json:"link"`
	SHA256 string `json:"sha256"`
	Dir    bool   `json:"dir"`
}

func rowsOf(t *testing.T, b *callerio.Bundle) []manifestRow {
	t.Helper()
	var m struct {
		Entries []manifestRow `json:"entries"`
		V       int           `json:"v"`
	}
	if err := json.Unmarshal(b.Manifest, &m); err != nil || m.V != 1 {
		t.Fatalf("manifest %s: %v", b.Manifest, err)
	}
	return m.Entries
}

func put(t *testing.T, path string, mode os.FileMode, data string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
}

// The manifest is the team-mode tree: modes normalised, private files left out, links kept, an empty file with no blob.
func TestPrepareBundleManifest(t *testing.T) {
	root := t.TempDir()
	put(t, filepath.Join(root, "main.js"), 0o664, "js")
	put(t, filepath.Join(root, "bin", "tool"), 0o750, "tool")
	put(t, filepath.Join(root, "empty"), 0o444, "")
	put(t, filepath.Join(root, "private.key"), 0o600, "secret")
	if err := os.Symlink("main.js", filepath.Join(root, "current")); err != nil {
		t.Fatal(err)
	}
	b, err := callerio.PrepareBundle(t.Context(), root, "")
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	rows := rowsOf(t, b)
	var paths []string
	for _, r := range rows {
		paths = append(paths, r.Path)
	}
	if got := strings.Join(paths, " "); got != "bin bin/tool current empty main.js" {
		t.Fatalf("entries in walk order, without the private file: %s", got)
	}
	want := map[string]int64{"bin/tool": 0o755, "main.js": 0o644, "empty": 0o644}
	for _, r := range rows {
		if w, ok := want[r.Path]; ok && (r.Mode == nil || *r.Mode != w) {
			t.Errorf("%s has mode %v, want %o", r.Path, r.Mode, w)
		}
		if r.Dir && (r.Mode != nil || r.Size != nil) {
			t.Errorf("directory %s carries a mode or size", r.Path)
		}
	}
	if len(b.Files) != 2 || strings.Contains(string(b.Manifest), "secret") {
		t.Fatalf("files that carry bytes: %+v", b.Files)
	}
	for _, f := range b.Files {
		file, err := b.Open(t.Context(), f)
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
}

func TestPrepareBundleRefusals(t *testing.T) {
	home := t.TempDir()
	put(t, filepath.Join(home, "profile"), 0o644, "p") // a small home, so only the home rule can refuse it
	tree := filepath.Join(t.TempDir(), "app")
	put(t, filepath.Join(tree, "a"), 0o644, "a")
	deep := tree
	for range 33 {
		deep = filepath.Join(deep, "d")
	}
	put(t, filepath.Join(deep, "f"), 0o644, "f")
	escape := t.TempDir()
	put(t, filepath.Join(escape, "x"), 0o644, "x")
	if err := os.Symlink("../../etc/passwd", filepath.Join(escape, "link")); err != nil {
		t.Fatal(err)
	}
	// os.Root.Stat answers ErrNotExist, not an escape error, for these: only the link rule keeps them out of the manifest.
	dangling := t.TempDir()
	put(t, filepath.Join(dangling, "b", "f"), 0o644, "f")
	if err := os.Symlink("b/../../x", filepath.Join(dangling, "l")); err != nil {
		t.Fatal(err)
	}
	missing := t.TempDir()
	put(t, filepath.Join(missing, "f"), 0o644, "f")
	if err := os.Symlink("missing/../../../etc/passwd", filepath.Join(missing, "m")); err != nil {
		t.Fatal(err)
	}
	empty := t.TempDir()
	hasFIFO := t.TempDir()
	if err := mkfifo(filepath.Join(hasFIFO, "pipe")); err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		want error
		path string
	}{
		"the home directory":               {path: home},
		"a directory over the depth limit": {path: tree},
		"a link leaving the tree":          {path: escape},
		"a dangling link through a dir":    {path: dangling},
		"a dangling link through nothing":  {path: missing},
		"an empty directory":               {path: empty, want: callerio.ErrEmptyBundle},
		"a fifo":                           {path: hasFIFO},
	} {
		b, err := callerio.PrepareBundle(t.Context(), tc.path, home)
		if err == nil {
			b.Close()
			t.Errorf("%s was accepted", name)
		} else if tc.want != nil && !errors.Is(err, tc.want) {
			t.Errorf("%s: %v, want %v", name, err, tc.want)
		}
	}
	if b, err := callerio.PrepareBundle(t.Context(), "/", home); err == nil {
		b.Close()
		t.Error("the root directory was accepted")
	}
}

// A file reopened for sending must be the one the manifest named: not a link planted since, not a different size.
func TestBundleOpenRefusesAChangedFile(t *testing.T) {
	root := t.TempDir()
	put(t, filepath.Join(root, "a"), 0o644, "one")
	put(t, filepath.Join(root, "b"), 0o644, "two")
	b, err := callerio.PrepareBundle(t.Context(), root, "")
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	if err = os.WriteFile(filepath.Join(root, "a"), []byte("one, longer"), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
	if err = os.Remove(filepath.Join(root, "b")); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink("a", filepath.Join(root, "b")); err != nil {
		t.Fatal(err)
	}
	for _, f := range b.Files {
		if file, openErr := b.Open(t.Context(), f); openErr == nil {
			_ = file.Close()
			t.Errorf("%s was reopened after it changed", f.Path)
		}
	}
}

func TestPrepareBundleStopsWithItsContext(t *testing.T) {
	root := t.TempDir()
	put(t, filepath.Join(root, "a"), 0o644, "a")
	ctx, cancel := cancelled(t)
	defer cancel()
	if b, err := callerio.PrepareBundle(ctx, root, ""); err == nil {
		b.Close()
		t.Fatal("a cancelled context prepared a bundle")
	}
}

// PrepareRemote sends a directory by content and a file as a file; Close is safe either way.
func TestPrepareRemoteBundlesDirectories(t *testing.T) {
	root := t.TempDir()
	put(t, filepath.Join(root, "app", "a"), 0o644, "a")
	put(t, filepath.Join(root, "plan.yaml"), 0o644, "steps: []")
	grammar := &schema.Grammar{Arguments: []*schema.Argument{
		{Name: "app", IOKind: schema.InDir}, {Name: "plan", IOKind: schema.InFile},
	}}
	args := schema.RawArgs{"app": json.RawMessage(`"` + filepath.Join(root, "app") + `"`), "plan": json.RawMessage(`"` + filepath.Join(root, "plan.yaml") + `"`)}
	transfer, err := callerio.PrepareRemote(t.Context(), grammar, args, "")
	if err != nil {
		t.Fatal(err)
	}
	defer transfer.Close()
	if len(transfer.Specs) != 2 || len(transfer.Files) != 2 || len(transfer.Bundles) != 2 {
		t.Fatalf("slots: %d specs, %d files, %d bundles", len(transfer.Specs), len(transfer.Files), len(transfer.Bundles))
	}
	for i, spec := range transfer.Specs {
		isDir := spec.Kind == wire.FDInDir
		if isDir != (transfer.Bundles[i] != nil) || isDir != (transfer.Files[i] == nil) {
			t.Errorf("slot %d (%s): file %v, bundle %v", i, spec.Kind, transfer.Files[i], transfer.Bundles[i])
		}
	}
	if file := transfer.Files[1]; file != nil {
		if data, _ := io.ReadAll(file); string(data) != "steps: []" {
			t.Errorf("file input reads %q", data)
		}
	}
}

// flipCtx reports cancellation after a fixed number of Err calls: a cancel that arrives while a walk is running.
type flipCtx struct {
	context.Context
	calls atomic.Int32
	after int32
}

func (c *flipCtx) Err() error {
	if c.calls.Add(1) > c.after {
		return context.Canceled
	}
	return nil
}

// A tree of only directories reads no file, so only the walk's own check can notice a cancel.
func TestPrepareBundleStopsWhenCancelledDuringTheWalk(t *testing.T) {
	root := t.TempDir()
	for i := range 40 {
		if err := os.Mkdir(filepath.Join(root, fmt.Sprintf("d%02d", i)), 0o750); err != nil {
			t.Fatal(err)
		}
	}
	b, err := callerio.PrepareBundle(&flipCtx{Context: t.Context(), after: 5}, root, "")
	if err == nil {
		b.Close()
		t.Fatal("the walk ignored a cancelled context")
	}
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("%v, want context.Canceled", err)
	}
}
