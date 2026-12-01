package workspace

import (
	"archive/tar"
	"bytes"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func put(t *testing.T, path, data string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}
}

// stamped is dirs as a run finds them, and what Add then puts in an archive.
func stamped(t *testing.T, dirs []string, run func()) (files map[string]string, count int, leftOut []string) {
	t.Helper()
	written, err := (&Space{}).Stamp(dirs)
	if err != nil {
		t.Fatal(err)
	}
	run()
	var body bytes.Buffer
	w := tar.NewWriter(&body)
	count, skipped, err := written.Add(t.Context(), w, "same-path")
	if err = errors.Join(err, w.Close()); err != nil {
		t.Fatal(err)
	}
	files = map[string]string{}
	for r := tar.NewReader(&body); ; {
		head, err := r.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		data, err := io.ReadAll(r)
		if err != nil {
			t.Fatal(err)
		}
		files[head.Name] = string(data)
	}
	for _, line := range skipped {
		name, _, _ := strings.Cut(line, ": ")
		leftOut = append(leftOut, name)
	}
	slices.Sort(leftOut)
	return files, count, leftOut
}

func TestOnlyWhatARunAddedOrChangedComesBack(t *testing.T) {
	t.Parallel()
	first, second := t.TempDir(), t.TempDir()
	put(t, filepath.Join(first, "steps", "app.json"), "{}")
	put(t, filepath.Join(second, "kept.txt"), "kept")
	put(t, filepath.Join(second, "same-size"), "before")
	if err := os.Symlink("kept.txt", filepath.Join(second, "came-with-the-copy")); err != nil {
		t.Fatal(err)
	}
	files, count, leftOut := stamped(t, []string{first, second}, func() {
		put(t, filepath.Join(first, "out", "App", "steps.jsonl"), "{}\n")
		put(t, filepath.Join(second, "same-size"), "after!")
		later := time.Now().Add(time.Hour)
		if err := os.Chtimes(filepath.Join(second, "same-size"), later, later); err != nil {
			t.Fatal(err)
		}
	})
	want := map[string]string{"same-path/0/out/App/steps.jsonl": "{}\n", "same-path/1/same-size": "after!"}
	if !maps.Equal(files, want) || count != 2 || len(leftOut) != 0 {
		t.Fatalf("took %v (%d), left out %v", files, count, leftOut)
	}
}

// The device writes these folders: no link it makes is followed, no second name of a file is read, and a name the caller's
// side would refuse is left out by name, not the whole of the archive.
func TestWhatTheDevicePlantsInAWritableFolderIsLeftOut(t *testing.T) {
	t.Parallel()
	dir, outside := t.TempDir(), t.TempDir()
	put(t, filepath.Join(outside, "secret"), "theirs")
	files, count, leftOut := stamped(t, []string{dir}, func() {
		for name, to := range map[string]string{"link": filepath.Join(outside, "secret"), "folder-link": outside} {
			if err := os.Symlink(to, filepath.Join(dir, name)); err != nil {
				t.Fatal(err)
			}
		}
		if err := os.Link(filepath.Join(outside, "secret"), filepath.Join(dir, "second-name")); err != nil {
			t.Fatal(err)
		}
		put(t, filepath.Join(dir, "A.png"), "A")
		put(t, filepath.Join(dir, "a.png"), "a")
		put(t, dir+"/new\nline", "n")
		put(t, filepath.Join(dir, "zz-huge"), "")
		if err := os.Truncate(filepath.Join(dir, "zz-huge"), maxWrittenBytes); err != nil {
			t.Fatal(err)
		}
	})
	if !maps.Equal(files, map[string]string{"same-path/0/A.png": "A"}) || count != 1 {
		t.Fatalf("took %v (%d)", slices.Collect(maps.Keys(files)), count)
	}
	want := []string{`"0/a.png"`, `"0/folder-link"`, `"0/link"`, `"0/new\nline"`, `"0/second-name"`, `"0/zz-huge"`}
	if !slices.Equal(leftOut, want) {
		t.Fatalf("left out %v", leftOut)
	}
}

// The device decides how much there is: what is looked at, how deep, and the names an archive may hold are all bounded, and
// what was cut off is named.
func TestTheWalkOfAWritableFolderIsBounded(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	files, count, leftOut := stamped(t, []string{dir}, func() {
		deep := dir + strings.Repeat("/d", maxWrittenDepth+2)
		put(t, deep+"/f", "x")
		// longer than a path may be: made a folder at a time, as the device's processes can
		root, err := os.OpenRoot(dir)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = root.Close() }()
		long := strings.Repeat(strings.Repeat("n", 250)+"/", 17)
		if err := errors.Join(root.MkdirAll(strings.TrimSuffix(long, "/"), 0o700), root.WriteFile(long+"f", []byte("x"), 0o600)); err != nil {
			t.Fatal(err)
		}
		put(t, dir+"/zz/first", "1")
	})
	if !maps.Equal(files, map[string]string{"same-path/0/zz/first": "1"}) || count != 1 || len(leftOut) != 2 {
		t.Fatalf("took %v (%d), left out %d", slices.Collect(maps.Keys(files)), count, len(leftOut))
	}
}

func TestOnlySoManyEntriesAreLookedAt(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	files, count, leftOut := stamped(t, []string{dir}, func() {
		for i := range maxWrittenSeen + 10 {
			if err := os.Mkdir(filepath.Join(dir, fmt.Sprintf("%06d", i)), 0o700); err != nil {
				t.Fatal(err)
			}
		}
		put(t, dir+"/zz", "past the bound")
	})
	if len(files) != 0 || count != 0 || len(leftOut) != 1 {
		t.Fatalf("took %v (%d), left out %v", files, count, leftOut)
	}
}
