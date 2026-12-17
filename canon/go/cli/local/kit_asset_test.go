package local

import (
	"os"
	"path/filepath"
	"testing"
)

// TestInstalledKitNamesOnlyARegularFile: `frostline version` names the kit's CanvasKit folder only when its files are plain files.
func TestInstalledKitNamesOnlyARegularFile(t *testing.T) {
	home := t.TempDir()
	if err := os.WriteFile(filepath.Join(home, "a.wasm"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(home, "a.wasm"), filepath.Join(home, "b.wasm")); err != nil {
		t.Fatal(err)
	}
	kit := InstalledKit(home)
	if path, ok := kit.KitAssetPath(t.Context(), "a.wasm"); !ok || path != filepath.Join(home, "a.wasm") {
		t.Fatalf("regular file: %q %v", path, ok)
	}
	for _, rel := range []string{"b.wasm", "c.wasm", "."} {
		if _, ok := kit.KitAssetPath(t.Context(), rel); ok {
			t.Fatalf("%s was named", rel)
		}
	}
}
