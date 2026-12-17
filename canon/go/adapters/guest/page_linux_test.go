package guest

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// EditPage writes only a plain page of the folder's account: a link, a FIFO, a second hard link or another account's page is
// refused, and nothing is written through it.
func TestEditPageRefusesWhatIsNotTheAccountsPlainPage(t *testing.T) {
	dir, folder := openTemp(t)
	set := func(b []byte) { b[0] = 7 }
	if err := dir.EditPage(t.Context(), "scene.demand", 64, 50*time.Millisecond, true, set); err != nil {
		t.Fatalf("a new page: %v", err)
	}
	if got, err := os.ReadFile(filepath.Join(folder, "scene.demand")); err != nil || len(got) != 64 || got[0] != 7 { //nolint:gosec // a test folder
		t.Fatalf("the page holds %v (%v)", got, err)
	}
	outside := filepath.Join(t.TempDir(), "target")
	if err := os.WriteFile(outside, make([]byte, 64), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(folder, "link.demand")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(folder, "fifo.demand"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(folder, "twice.demand"), make([]byte, 64), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(folder, "twice.demand"), filepath.Join(folder, "twice2.demand")); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]error{"fifo.demand": ErrNotRegular, "twice.demand": ErrLink} {
		if err := dir.EditPage(t.Context(), name, 64, 50*time.Millisecond, true, set); !errors.Is(err, want) {
			t.Errorf("%s: want %v, got %v", name, want, err)
		}
	}
	if err := dir.EditPage(t.Context(), "link.demand", 64, 50*time.Millisecond, true, set); err == nil {
		t.Error("a page reached through a link was edited")
	}
	if got, err := os.ReadFile(outside); err != nil || len(got) == 0 || got[0] != 0 { //nolint:gosec // a test folder
		t.Errorf("the link's target was written (%v)", err)
	}
	other := *dir
	other.uid++ // the same folder, pinned for another account
	if err := other.EditPage(t.Context(), "scene.demand", 64, 50*time.Millisecond, true, set); !errors.Is(err, ErrOwner) {
		t.Errorf("another account's page: %v", err)
	}
}
