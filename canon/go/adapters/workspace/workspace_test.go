package workspace

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/workspace/workspacetest"
	"frostline/domain/model"
	"frostline/ports"
)

func TestEveryScratchKindIsMadeInThePrivateRootAndSweptAtStart(t *testing.T) {
	t.Parallel()
	space := &Space{State: t.TempDir(), Proc: workspacetest.HostProc(t)}
	root, err := space.Root()
	if err != nil {
		t.Fatal(err)
	}
	for _, kind := range ports.Kinds {
		dir, scratchErr := space.Scratch(kind)
		if scratchErr != nil {
			t.Fatalf("%s: %v", kind, scratchErr)
		}
		if want := root; filepath.Dir(dir) != want && kind != ports.ScratchDevice {
			t.Fatalf("%s: made %s outside %s", kind, dir, root)
		}
		if st, statErr := os.Stat(dir); statErr != nil || st.Mode().Perm() != 0o700 {
			t.Fatalf("%s: %v %v", kind, st, statErr)
		}
	}
	keep := filepath.Join(root, "parked-blobs")
	if mkErr := os.Mkdir(keep, 0o700); mkErr != nil {
		t.Fatal(mkErr)
	}
	if sweepErr := space.Sweep(); sweepErr != nil {
		t.Fatal(sweepErr)
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) != 1 || entries[0].Name() != "parked-blobs" {
		t.Fatalf("left after the sweep: %v", entries)
	}
}

func TestAPrivateRootThatIsNotTheCoresOwnIsRefused(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	if err := os.Mkdir(filepath.Join(state, "core-io"), 0o755); err != nil { //nolint:gosec // the point of the test
		t.Fatal(err)
	}
	space := &Space{State: state, Proc: workspacetest.HostProc(t)}
	if _, err := space.Root(); err == nil || !strings.Contains(err.Error(), "invalid private") {
		t.Fatalf("a group-readable root was accepted: %v", err)
	}
	if dir, err := space.Scratch(ports.ScratchArchive); err == nil || dir != "" {
		t.Fatalf("made %q in a root that is not private: %v", dir, err)
	}
}

// A call run in an up device's launch tree is staged below io/ in that device's own folder, beside its prefix: a folder only the
// core reaches, made there and nowhere else, and a stopped core's leftovers there are swept at the next start.
func TestACallsStagingIsBesideTheDevicesPrefixAndSwept(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	own := filepath.Join(state, "dn-0123abcd")
	if err := os.MkdirAll(filepath.Join(own, "p"), 0o700); err != nil {
		t.Fatal(err)
	}
	space := &Space{State: state, Proc: workspacetest.HostProc(t)}
	dir, err := space.Staging(model.NewGuestPath(filepath.Join(own, "p")))
	if err != nil {
		t.Fatal(err)
	}
	if filepath.Dir(dir) != filepath.Join(own, "io") || !strings.HasPrefix(filepath.Base(dir), "test-") {
		t.Fatalf("staged %s, not in %s/io", dir, own)
	}
	for _, folder := range []string{dir, filepath.Dir(dir)} {
		if st, statErr := os.Lstat(folder); statErr != nil || st.Mode() != os.ModeDir|0o700 {
			t.Fatalf("%s: %v %v", folder, st, statErr)
		}
	}
	keep := filepath.Join(own, "io", "kept")
	if err := os.Mkdir(keep, 0o700); err != nil {
		t.Fatal(err)
	}
	// io/ that is a link is not the core's: the sweep never walks through it
	elsewhere := t.TempDir()
	linked := filepath.Join(state, "dn-00000001")
	if err := os.MkdirAll(filepath.Join(elsewhere, "test-1"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(linked, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, filepath.Join(linked, "io")); err != nil {
		t.Fatal(err)
	}
	if err := space.Sweep(); err != nil {
		t.Fatal(err)
	}
	if left, readErr := os.ReadDir(filepath.Join(own, "io")); readErr != nil || len(left) != 1 || left[0].Name() != "kept" {
		t.Fatalf("left after the sweep: %v %v", left, readErr)
	}
	if _, err := os.Stat(filepath.Join(elsewhere, "test-1")); err != nil {
		t.Fatalf("the sweep went through a link: %v", err)
	}
}

// Only a device prefix of this state directory has a staging folder made beside it, and only in a device folder and an io/
// that are the core's own: never through a link.
func TestAStagingOutsideADevicesOwnFolderIsRefused(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	elsewhere := t.TempDir()
	for _, dir := range []string{"dn-0123abcd", "dn-00000001", "dn-00000002", "other"} {
		if err := os.MkdirAll(filepath.Join(state, dir, "p"), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.MkdirAll(filepath.Join(elsewhere, "dn-0123abcd", "p"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, filepath.Join(state, "dn-00000001", "io")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(state, "dn-00000002", "io"), 0o755); err != nil { //nolint:gosec // the point of the test
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(state, "dn-0123abcd"), filepath.Join(state, "dn-00000003")); err != nil {
		t.Fatal(err)
	}
	space := &Space{State: state, Proc: workspacetest.HostProc(t)}
	for _, prefix := range []string{
		filepath.Join(state, "other", "p"),
		filepath.Join(state, "dn-0123abcd"),
		filepath.Join(state, "dn-0123abcd", "q"),
		filepath.Join(elsewhere, "dn-0123abcd", "p"),
		filepath.Join(state, "dn-00000001", "p"),
		filepath.Join(state, "dn-00000002", "p"),
		filepath.Join(state, "dn-00000003", "p"),
		"dn-0123abcd/p",
		"",
	} {
		if dir, err := space.Staging(model.NewGuestPath(prefix)); err == nil || dir != "" {
			t.Errorf("%s: staged %q", prefix, dir)
		}
	}
	if left, err := os.ReadDir(elsewhere); err != nil || len(left) != 1 {
		t.Fatalf("made something outside the state directory: %v %v", left, err)
	}
	if _, err := os.Lstat(filepath.Join(state, "other", "io")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("made io/ beside a folder that is not a device's: %v", err)
	}
}
