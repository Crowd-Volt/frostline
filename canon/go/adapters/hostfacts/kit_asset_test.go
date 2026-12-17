package hostfacts

import (
	"os"
	"path/filepath"
	"testing"
)

// TestKitAssetPathNamesOnlyARegularFileInsideTheKit: a link or a missing file is not named, and a path cannot climb out.
func TestKitAssetPathNamesOnlyARegularFileInsideTheKit(t *testing.T) {
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "canvaskit")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "canvaskit.js"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(dir, "canvaskit.js"), filepath.Join(dir, "canvaskit.wasm")); err != nil {
		t.Fatal(err)
	}
	kit := KitFiles{Home: home}
	if path, ok := kit.KitAssetPath(t.Context(), "stack/canvaskit/canvaskit.js"); !ok || path != filepath.Join(dir, "canvaskit.js") {
		t.Fatalf("regular file: %q %v", path, ok)
	}
	for _, rel := range []string{"stack/canvaskit/canvaskit.wasm", "stack/canvaskit/none.js", "stack/canvaskit"} {
		if _, ok := kit.KitAssetPath(t.Context(), rel); ok {
			t.Fatalf("%s was named", rel)
		}
	}
	if path, ok := kit.KitAssetPath(t.Context(), "../../stack/canvaskit/canvaskit.js"); !ok || path != filepath.Join(dir, "canvaskit.js") {
		t.Fatalf("climbed out of the kit: %q %v", path, ok)
	}
}
