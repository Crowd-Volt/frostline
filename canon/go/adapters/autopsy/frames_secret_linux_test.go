package autopsy_test

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/autopsy"
	domain "frostline/domain/autopsy"
)

// A device's frames folder holds the hosted daemons' environment dumps (<job>-spawn-env.txt: every variable verbatim) and,
// while a launch runs, the 0600 child-variable files (.fl-child-env). Autopsy quotes matching lines, and its answer leaves the
// box (serve callers, `frostline report`, the CI example's uploaded report), so it never reads either; the daemons' own logs
// in the same folder still count.
func TestAutopsySkipsEnvironmentDumpsAndDotfilesInFrames(t *testing.T) {
	for _, c := range []struct{ name, text, marker string }{
		{"lsd-spawn-env.txt", "FROSTLINE_CHILD_ENV_API=Fatal error: dumpmarker4711\nPATH=/usr/bin\n", "dumpmarker4711"},
		{".fl-child-env", "API_TOKEN\tFatal error: childmarker4712\n", "childmarker4712"},
		{".fl-child-args", "Fatal error: argsmarker4713\n", "argsmarker4713"},
		{"lsd.stderr", "Fatal error: daemonmarker4714\n", ""},
	} {
		got := autopsyWithFrames(t, c.name, c.text)
		if c.marker != "" && strings.Contains(got, c.marker) {
			t.Errorf("autopsy quoted frames/%s: %.400s", c.name, got)
		}
		if c.marker == "" && !strings.Contains(got, "daemonmarker4714") {
			t.Errorf("a daemon's own log in frames is no longer read: %.400s", got)
		}
	}
}

// autopsyWithFrames answers for a run whose session's frames folder holds one file.
func autopsyWithFrames(t *testing.T, name, text string) string {
	t.Helper()
	state := t.TempDir()
	run := filepath.Join(state, "runs", "r1")
	frames := filepath.Join(state, "frames")
	for _, d := range []string{run, frames} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	for path, body := range map[string]string{filepath.Join(run, "stderr.log"): "app started\n", filepath.Join(frames, name): text} {
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	f, rerr := autopsy.OpenFolder("", run)
	if rerr != nil {
		t.Fatal(rerr.Message)
	}
	src := &domain.Source{Run: f, Name: "r1", Path: run, Extra: []domain.ExtraRoot{{Label: "frames", Path: frames}},
		OpenExtra: func(label, path string) (domain.Folder, *domain.RootError) {
			f, err := autopsy.OpenFolder(label, path)
			if err != nil {
				return nil, err
			}
			return f, nil
		}}
	return string(domain.Marshal(domain.Analyze(src, domain.Options{Now: time.Now, Seconds: 30})))
}
