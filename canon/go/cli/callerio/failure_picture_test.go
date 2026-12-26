package callerio

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// A failed flow's picture goes into the caller's own state folder, never into the folder the flow was typed in, which is mostly a
// project; a caller whose state folder cannot be written has /tmp.
func TestAFailurePictureStaysOutOfTheProject(t *testing.T) {
	now := time.Date(2026, 12, 22, 9, 5, 7, 0, time.UTC)
	const name = "flow-failure-20261222-090507.png"
	project, home, state := t.TempDir(), t.TempDir(), t.TempDir()
	t.Chdir(project)
	shut := filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(shut, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ state, home, want string }{
		{"", home, filepath.Join(home, ".local", "state", "frostline", "flow-failures")},
		{state, home, filepath.Join(state, "frostline", "flow-failures")},
		{shut, home, "/tmp"},
		{"", "", "/tmp"},
	} {
		if got := localFailurePicture(c.state, c.home, now); got != filepath.Join(c.want, name) {
			t.Errorf("state %q, home %q: %s, want it in %s", c.state, c.home, got, c.want)
		}
	}
	if left, err := os.ReadDir(project); err != nil || len(left) != 0 {
		t.Errorf("in the project: %v, %v", left, err)
	}
}

// Nobody clears that folder by hand, so it holds the last pictures only.
func TestOldFailurePicturesGo(t *testing.T) {
	state := t.TempDir()
	dir := filepath.Join(state, "frostline", "flow-failures")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range failurePictures + 5 {
		if err := os.WriteFile(filepath.Join(dir, fmt.Sprintf("flow-failure-20261201-%06d.png", i)), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	mine := filepath.Join(dir, "notes.txt")
	if err := os.WriteFile(mine, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	next := localFailurePicture(state, "", time.Date(2026, 12, 22, 9, 5, 7, 0, time.UTC))
	left, globErr := filepath.Glob(filepath.Join(dir, "flow-failure-*.png"))
	if globErr != nil || len(left) == 0 {
		t.Fatalf("no picture is left: %v", globErr)
	}
	if len(left) == 0 || len(left) != failurePictures-1 || filepath.Base(left[0]) != "flow-failure-20261201-000006.png" || filepath.Dir(next) != dir {
		t.Errorf("%d left: %s", len(left), left)
	}
	if _, err := os.Stat(mine); err != nil {
		t.Error(err)
	}
}
