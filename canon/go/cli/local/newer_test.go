package local

import (
	"os"
	"path/filepath"
	"testing"
)

// After an update the front of the kit that is in needs no other kit, only its core started again; any other front is newer than the kit.
func TestTheWayToANewerCoreDependsOnWhoseFrontItIs(t *testing.T) {
	t.Parallel()
	top, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	kit, prefix := filepath.Join(top, "kits", "two"), filepath.Join(top, "frostline")
	if err := os.MkdirAll(kit, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(kit, prefix); err != nil {
		t.Fatal(err)
	}
	const front = "/libexec/frostline-client/frostline-linux-arm64"
	for self, way := range map[string]string{
		kit + front:                 "systemctl --user restart frostline-core.service",
		kit + "-older" + front:      "frostline update",
		"/home/ana/clone/frostline": "frostline update",
		"":                          "frostline update",
	} {
		if got := wayToANewerCore(self, prefix); got != way {
			t.Errorf("%s: %s", self, got)
		}
	}
	if got := wayToANewerCore(kit+front, filepath.Join(top, "nothing")); got != "frostline update" {
		t.Error("no kit is in:", got)
	}
}
