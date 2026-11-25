package guest_test

import (
	"os"
	"path/filepath"
	"testing"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/domain/model"
)

func openGuestFrames(t *testing.T, files map[string]string) *guest.Directory {
	t.Helper()
	dir := t.TempDir()
	for name, body := range files {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return pinFrames(t, dir)
}

// pinFrames pins dir beneath its parent, as a host record's frames path is pinned beneath the host's state folder.
func pinFrames(t *testing.T, dir string) *guest.Directory {
	t.Helper()
	state := filepath.Dir(dir)
	anchor, err := os.Open(state) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = anchor.Close() })
	pinned, err := guest.OpenPath(t.Context(), anchor, model.NewHostPath(state), model.NewGuestPath(dir), uint32(os.Getuid())) //nolint:gosec // a user id
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = pinned.Close() })
	return pinned
}

func TestReadAnimationPendingThroughTheRealGuestDoor(t *testing.T) {
	cases := map[string]struct {
		files map[string]string
		want  bool
	}{
		"no file":               {map[string]string{}, false},
		"running":               {map[string]string{"animation-pending": "1\n"}, true},
		"not running":           {map[string]string{"animation-pending": "0\n"}, false},
		"other content":         {map[string]string{"animation-pending": "yes\n"}, false},
		"without the newline":   {map[string]string{"animation-pending": "1"}, false},
		"longer than the bound": {map[string]string{"animation-pending": "1\n" + string(make([]byte, 64))}, false},
		"empty":                 {map[string]string{"animation-pending": ""}, false},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			if got := frames.ReadAnimationPending(t.Context(), openGuestFrames(t, c.files)); got != c.want {
				t.Fatalf("pending = %v, want %v", got, c.want)
			}
		})
	}
}

func TestReadAnimationPendingTreatsAnUnreadableFileAsRunning(t *testing.T) {
	dir := t.TempDir()
	if err := os.Mkdir(filepath.Join(dir, "animation-pending"), 0o700); err != nil { // not a regular file
		t.Fatal(err)
	}
	pinned := pinFrames(t, dir)
	if !frames.ReadAnimationPending(t.Context(), pinned) {
		t.Fatal("a file the host cannot trust was read as no animation: unknown is never 'no'")
	}
}
