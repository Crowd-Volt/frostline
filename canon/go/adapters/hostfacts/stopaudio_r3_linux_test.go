package hostfacts

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

// labAudioBox is askBox with the run folder in the lab's own runs folder (LAB/stack/runs, not STATE/runs), as the lab's stop
// runs it; it returns the box, its stopper and that run folder.
func labAudioBox(t *testing.T) (*stopBox, *Stopper, string) {
	t.Helper()
	b, s := askBox(t)
	runs := filepath.Join(t.TempDir(), "stack", "runs")
	run := filepath.Join(runs, "s1")
	if err := os.MkdirAll(run, 0o750); err != nil {
		t.Fatal(err)
	}
	s.Runs = runs
	b.set("run", run)
	return b, s, run
}

// R3-4: on the lab layout the audio copy is kept in the run's own folder, as the stop note is.
func TestTheAudioCopyIsKeptInTheRunFolderOfTheLabLayout(t *testing.T) {
	b, s, run := labAudioBox(t)
	gdtL2Audio(t, b, 100, []byte(`{"rate": 24000}`))
	got, err := gdtL2Ask(t, s, "s1")
	if err != nil {
		t.Fatal(err)
	}
	if want := fmt.Sprintf(`{"dir":%q,"bytes":%d}`, filepath.Join(run, "audio"), 44+400); string(got.Audio) != want {
		t.Fatalf("audio %s, want %s", got.Audio, want)
	}
	if kept, _ := os.ReadFile(filepath.Join(run, "audio", "device.json")); string(kept) != `{"rate": 24000}` { //nolint:gosec // the test's own folder
		t.Fatalf("device.json kept as %q", kept)
	}
	if info, err := os.Stat(filepath.Join(run, "audio", "device.wav")); err != nil || info.Size() != 44+400 {
		t.Fatalf("device.wav: %v %v", info, err)
	}
}

// R3-4: a link planted at the audio folder of a lab run is not followed.
func TestTheAudioCopyOnTheLabLayoutNeverFollowsALinkAtTheAudioFolder(t *testing.T) {
	b, s, run := labAudioBox(t)
	gdtL2Audio(t, b, 10, nil)
	elsewhere := t.TempDir()
	if err := os.Symlink(elsewhere, filepath.Join(run, "audio")); err != nil {
		t.Fatal(err)
	}
	got, err := gdtL2Ask(t, s, "s1")
	if err != nil || !bytes.HasPrefix(got.Audio, []byte(`{"error":`)) {
		t.Fatalf("%s %v", got.Audio, err)
	}
	if entries, _ := os.ReadDir(elsewhere); len(entries) != 0 {
		t.Fatalf("the copy went through the link: %v", entries)
	}
}
