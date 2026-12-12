package hostfacts

import (
	"os"
	"path/filepath"
	"testing"
)

// labNoteBox is a Stopper whose runs are the lab's own (LAB/stack/runs, not STATE/runs); it returns it and that runs folder.
func labNoteBox(t *testing.T) (*Stopper, string) {
	t.Helper()
	b := newStopBox(t)
	runs := filepath.Join(t.TempDir(), "stack", "runs")
	if err := os.MkdirAll(runs, 0o750); err != nil {
		t.Fatal(err)
	}
	s := b.stopper()
	s.Runs = runs
	return s, runs
}

func notes(t *testing.T, roots ...string) (found []string) {
	t.Helper()
	for _, root := range roots {
		_ = filepath.WalkDir(root, func(p string, _ os.DirEntry, _ error) error {
			if filepath.Base(p) == stopRequests {
				found = append(found, p)
			}
			return nil
		})
	}
	return found
}

// L3c-d: a run folder directly in the configured runs folder gets the note, 0600; the same rules as STATE/runs apply (a link
// anywhere on the way is not followed, and a run that is not a direct child of the runs folder is not written).
func TestAStopNoteGoesToTheRunFolderUnderTheConfiguredRuns(t *testing.T) {
	s, runs := labNoteBox(t)
	if err := os.Mkdir(filepath.Join(runs, "s1"), 0o750); err != nil {
		t.Fatal(err)
	}
	s.noteStop(map[string]any{"run": filepath.Join(runs, "s1")}, obj{{k: "action", v: "stop"}})
	st, err := os.Stat(filepath.Join(runs, "s1", stopRequests))
	if err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("the note: %v %v", st, err)
	}
}

// A runs folder configured with a trailing slash is the same folder: the note lands in its run folder and nowhere under a doubled name.
func TestAStopNoteUnderARunsFolderSpelledWithATrailingSlashGoesToTheSameRunFolder(t *testing.T) {
	s, runs := labNoteBox(t)
	s.Runs = runs + "/"
	if err := os.Mkdir(filepath.Join(runs, "s1"), 0o750); err != nil {
		t.Fatal(err)
	}
	s.noteStop(map[string]any{"run": filepath.Join(runs, "s1")}, obj{{k: "action", v: "stop"}})
	if got := notes(t, filepath.Dir(runs)); len(got) != 1 || got[0] != filepath.Join(runs, "s1", stopRequests) {
		t.Fatalf("notes %v, want only the run folder's", got)
	}
}

func TestAStopNoteIsNotWrittenThroughALinkOrOutsideTheRuns(t *testing.T) {
	outside := t.TempDir()
	victim := filepath.Join(t.TempDir(), "victim")
	if err := os.WriteFile(victim, []byte("keep\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, run := range map[string]func(runs string) string{
		"dotdot":   func(runs string) string { return filepath.Join(runs, "..", "..", filepath.Base(outside)) },
		"raw":      func(runs string) string { return runs + "/s1/../../x" },
		"deeper":   func(runs string) string { return filepath.Join(runs, "s1", "inner") },
		"sibling":  func(runs string) string { return filepath.Join(filepath.Dir(runs), "other") },
		"absolute": func(string) string { return outside },
		"relative": func(string) string { return "s1" },
		"slash":    func(runs string) string { return runs + "/s1/" },
		"runs":     func(runs string) string { return runs },
		"link":     func(runs string) string { return filepath.Join(runs, "linked") },
	} {
		t.Run(name, func(t *testing.T) {
			s, runs := labNoteBox(t)
			for _, d := range []string{filepath.Join(runs, "s1", "inner"), filepath.Join(filepath.Dir(runs), "other")} {
				if err := os.MkdirAll(d, 0o750); err != nil {
					t.Fatal(err)
				}
			}
			if err := os.Symlink(outside, filepath.Join(runs, "linked")); err != nil {
				t.Fatal(err)
			}
			s.noteStop(map[string]any{"run": run(runs)}, obj{{k: "action", v: "stop"}})
			if got := notes(t, outside, runs, filepath.Join(filepath.Dir(runs), "other")); len(got) != 0 {
				t.Fatalf("run %q: notes written at %v", run(runs), got)
			}
		})
	}
	t.Run("note is a link", func(t *testing.T) {
		s, runs := labNoteBox(t)
		if err := os.Mkdir(filepath.Join(runs, "s1"), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(victim, filepath.Join(runs, "s1", stopRequests)); err != nil {
			t.Fatal(err)
		}
		s.noteStop(map[string]any{"run": filepath.Join(runs, "s1")}, obj{{k: "action", v: "stop"}})
		if got, _ := os.ReadFile(victim); string(got) != "keep\n" { //nolint:gosec // the test's own temp file
			t.Fatalf("the note went through the link: %q", got)
		}
	})
	t.Run("runs folder is a link", func(t *testing.T) {
		s, runs := labNoteBox(t)
		moved := filepath.Join(filepath.Dir(runs), "moved")
		if err := os.Rename(runs, moved); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(moved, runs); err != nil {
			t.Fatal(err)
		}
		if err := os.Mkdir(filepath.Join(moved, "s1"), 0o750); err != nil {
			t.Fatal(err)
		}
		s.noteStop(map[string]any{"run": filepath.Join(runs, "s1")}, obj{{k: "action", v: "stop"}})
		if got := notes(t, moved); len(got) != 0 {
			t.Fatalf("the note went through the runs folder's link: %v", got)
		}
	})
	t.Run("run folder others can write", func(t *testing.T) {
		s, runs := labNoteBox(t)
		if err := os.Mkdir(filepath.Join(runs, "s1"), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(filepath.Join(runs, "s1"), 0o777); err != nil { //nolint:gosec // a run folder others can write, refused
			t.Fatal(err)
		}
		s.noteStop(map[string]any{"run": filepath.Join(runs, "s1")}, obj{{k: "action", v: "stop"}})
		if got := notes(t, runs); len(got) != 0 {
			t.Fatalf("a note in a folder anyone can write: %v", got)
		}
	})
}
