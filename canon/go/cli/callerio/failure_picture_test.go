package callerio

import (
	"path/filepath"
	"testing"
	"time"
)

// A failed flow's picture goes in the first of the working folder, home and /tmp that can be written; a caller with no working folder
// or home has the others.
func TestAFailurePictureGoesWhereTheCallerCanWrite(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 5, 7, 0, time.UTC)
	const name = "flow-failure-090507.png"
	cwd, home, gone := t.TempDir(), t.TempDir(), filepath.Join(t.TempDir(), "gone")
	for _, c := range []struct{ cwd, home, want string }{
		{cwd, home, cwd}, {gone, home, home}, {"", home, home}, {gone, "", "/tmp"}, {"", "", "/tmp"},
	} {
		if got := localFailurePicture(c.cwd, c.home, now); got != filepath.Join(c.want, name) {
			t.Errorf("from %q, home %q: %s, want it in %s", c.cwd, c.home, got, c.want)
		}
	}
}
