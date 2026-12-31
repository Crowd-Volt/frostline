package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"unicode"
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
		`{"saved": true, "files": 3}` + "\n":      {"", true},
		"warning: x\n" + `{"saved": true}` + "\n": {"", true},
		`{"saved": true, "left_out": [{"name": "a\u001bb", "older": true}, {"name": "c"}, {"name": "d"}, {"name": "e"}], "left_out_count": 30}` + "\n": {"ab (the older copy stays), c (no older copy), d (no older copy), 27 more", true},
		`{"saved": false, "why": "the restore was skipped (x)"}` + "\n":                                                                                {"the restore was skipped", false},
		`{"saved": false, "error": "OSError(28, 'No space left on device')"}` + "\n":                                                                   {"No space left on device", false},
		`{"saved": false}` + "\n": {"the save failed", false},
		`{"saved": false, "why": "\u001b\u0007", "error": "\u009b"}` + "\n":      {"the save failed", false},
		"Traceback (most recent call last):\nOSError: no space left on device\n": {"the save did not answer", false},
		"": {"the save did not answer", false},
	} {
		if err := os.WriteFile(record, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		expect(c.saved, c.why)
	}
	// The record is the app's: what it says reaches the operator's terminal as one short line of printable text.
	escape := "\x1b]0;owned\x07\x1b[2J\u202e"
	for text, prefix := range map[string]string{
		`{"saved": false, "why": "` + strings.Repeat("w", 60000) + `\u001b[31m"}` + "\n":     "",
		`{"saved": false, "error": "full` + `\u001b]0;owned\u0007\nline two\r` + `"}` + "\n": "the save failed: ",
		"warning\n" + escape + strings.Repeat("x", 300) + "\n":                               "the save did not answer: ",
	} {
		if err := os.WriteFile(record, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		got, said := saved(t.Context(), run)
		if got || !strings.HasPrefix(said, prefix) || len([]rune(said)) > len(prefix)+200+3 ||
			strings.IndexFunc(said, func(r rune) bool { return !unicode.IsPrint(r) }) >= 0 {
			t.Fatalf("an app's record reached the message as %d characters: %q", len([]rune(said)), said[:min(len(said), 300)])
		}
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
