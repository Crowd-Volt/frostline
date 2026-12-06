package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The last save of a run's app data is what the runner's record says it is: the last line, whatever came before it.
func TestAStopSavedTheAppDataWhenItsRecordSaysSo(t *testing.T) {
	apps, _ := webGLBox(t)
	run := filepath.Join(apps.State, "runs", "r1")
	if err := os.MkdirAll(filepath.Join(run, "run"), 0o700); err != nil {
		t.Fatal(err)
	}
	record := filepath.Join(run, "run", "appdata-save.json")
	saved := FinalSave(apps.State, apps.UID)
	expect := func(want bool, why string) {
		t.Helper()
		if got, said := saved(t.Context(), run); got != want || !strings.Contains(said, why) {
			t.Fatalf("saved %v %q, want %v %q", got, said, want, why)
		}
	}
	expect(false, "no record of a save")
	for text, c := range map[string]struct {
		why   string
		saved bool
	}{
		`{"saved": true, "files": 3}` + "\n":                                         {"", true},
		"warning: x\n" + `{"saved": true}` + "\n":                                    {"", true},
		`{"saved": false, "why": "the restore was skipped (x)"}` + "\n":              {"the restore was skipped", false},
		`{"saved": false, "error": "OSError(28, 'No space left on device')"}` + "\n": {"No space left on device", false},
		`{"saved": false}` + "\n":                                                    {"the save failed", false},
		"Traceback (most recent call last):\nOSError: no space left on device\n":     {"the save did not answer", false},
		"": {"the save did not answer", false},
	} {
		if err := os.WriteFile(record, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		expect(c.saved, c.why)
	}
	elsewhere := filepath.Join(t.TempDir(), "other")
	if err := os.WriteFile(elsewhere, []byte(`{"saved": true}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(record); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, record); err != nil {
		t.Fatal(err)
	}
	if got, _ := saved(t.Context(), run); got {
		t.Fatal("a link to a file elsewhere was believed")
	}
	if got, _ := saved(t.Context(), t.TempDir()); got {
		t.Fatal("a folder that is no run's was believed")
	}
}
