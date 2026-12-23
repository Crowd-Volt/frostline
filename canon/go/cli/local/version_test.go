package local

import (
	"os"
	"path/filepath"
	"testing"
)

// After an update the front of the kit that is in needs only its core started again; any other front is not the one that fits the core.
func TestTheWayToOneVersionDependsOnWhoseFrontItIs(t *testing.T) {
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
	const restart = "  After an update it moves to the new version by itself, as soon as your phones are down.\n" +
		"  Next:  systemctl --user daemon-reload && systemctl --user restart frostline-core.service   (if you cannot wait; not after an update that failed)\n"
	const installed = "  Next:  /usr/local/bin/frostline   (the installed one; this one comes from elsewhere)\n"
	const front = "/libexec/frostline-client/frostline-linux-arm64"
	for self, way := range map[string]string{
		kit + front:                 restart,
		kit + "-older" + front:      installed,
		"/home/ana/clone/frostline": installed,
		"":                          installed,
	} {
		if got := wayToOneVersion(self, prefix); got != way {
			t.Errorf("%s: %s", self, got)
		}
	}
	if got := wayToOneVersion(kit+front, filepath.Join(top, "nothing")); got != installed {
		t.Error("no kit is in:", got)
	}
}
