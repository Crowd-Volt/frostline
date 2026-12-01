package workspace

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/workspace/workspacetest"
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
		if want := root; filepath.Dir(dir) != want && kind != ports.ScratchHeadless {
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
