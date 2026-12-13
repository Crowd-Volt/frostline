package guest

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
)

// A device prefix names the folder of the state folder that holds it, once that folder's parent resolves to the state folder;
// any other path names none.
func TestDeviceFolderIsTheStateFoldersFolderThatHoldsThePrefix(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	elsewhere := t.TempDir()
	linked := filepath.Join(t.TempDir(), "state")
	if err := os.Symlink(state, linked); err != nil {
		t.Fatal(err)
	}
	stateDir := model.NewHostPath(state)
	for prefix, want := range map[string]string{
		filepath.Join(state, "dn-0123abcd", "p"):       "dn-0123abcd",
		filepath.Join(state, "dn-0123abcd", "p") + "/": "dn-0123abcd",
		filepath.Join(linked, "dn-0123abcd", "p"):      "dn-0123abcd",
		filepath.Join(state, "dn-0123abcd", "q"):       "",
		filepath.Join(state, "dn-0123abcd"):            "",
		filepath.Join(state, "x", "dn-0123abcd", "p"):  "",
		filepath.Join(elsewhere, "dn-0123abcd", "p"):   "",
		filepath.Join(state, "dn-0123abcd", "..", "p"): "",
		"dn-0123abcd/p": "",
		"/p":            "",
		"":              "",
	} {
		name, err := DeviceFolder(stateDir, model.NewGuestPath(prefix))
		if name != want || (want == "") != errors.Is(err, ErrEscape) {
			t.Errorf("%q: %q, %v; want %q", prefix, name, err, want)
		}
	}
}
