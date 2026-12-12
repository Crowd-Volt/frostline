//go:build linux && rootruling

package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/internal/statelayout"
)

const gdtL3bLaunchLine = "canon4.19 launch: services=False auto=True\n"

func gdtL3bLearn(t *testing.T, stdout func(path string), learnedFile string) (row map[string]any, learned string) {
	t.Helper()
	b := newTailBox(t)
	stdout(filepath.Join(b.run, "run", "launch.stdout"))
	path := filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")
	if learnedFile != "" {
		mustWrite(t, path, learnedFile)
	}
	s, _ := b.stopper(t, "")
	row = s.learnServices(t.Context(), "d1", b.record(), false)
	raw, _ := os.ReadFile(path) //nolint:gosec // the fixture
	return row, string(raw)
}

// RULING L3b-a: Python read launch.stdout with errors='replace', so one undecodable byte still taught the services; Go teaches nothing.
func TestGdtL3bALaunchOutputThatIsNotUTF8StillTeachesTheServices(t *testing.T) {
	row, file := gdtL3bLearn(t, func(p string) { mustWrite(t, p, "\xff\xfe junk\n"+gdtL3bLaunchLine) }, "")
	if row["state"] != "pending" || !strings.Contains(file, "com.demo") {
		t.Errorf("row %v, file %q", row, file)
	}
}

// RULING L3b-a: Python read launch.stdout at any size; Go refuses one over 16 MiB and teaches nothing.
func TestGdtL3bALaunchOutputOverSixteenMiBStillTeachesTheServices(t *testing.T) {
	row, file := gdtL3bLearn(t, func(p string) {
		mustWrite(t, p, gdtL3bLaunchLine)
		if err := os.Truncate(p, learnedStdoutMax+10); err != nil { // sparse: no 16 MiB is written
			t.Fatal(err)
		}
	}, "")
	if row["state"] != "pending" || !strings.Contains(file, "com.demo") {
		t.Errorf("row %v, file %q", row, file)
	}
}

// RULING L3b-b: Python's json.loads reads NaN, so the other apps' rows stayed; Go reads the file as no rows and writes it over.
func TestGdtL3bALearnedFileWithNaNKeepsTheOtherAppsRows(t *testing.T) {
	_, file := gdtL3bLearn(t, func(string) {}, `{"com.other": {"state": "on", "x": NaN}}`)
	if !strings.Contains(file, "com.other") || !strings.Contains(file, "com.demo") {
		t.Errorf("file %q", file)
	}
}

// RULING L3b-b: Python wrote an overflowing number as Infinity along with the new row; Go drops the write yet answers the row.
func TestGdtL3bAnAnsweredLearnedRowIsInTheFile(t *testing.T) {
	row, file := gdtL3bLearn(t, func(string) {}, `{"com.other": {"x": 1E400}}`)
	if row != nil && !strings.Contains(file, "com.demo") {
		t.Errorf("answered %v but the file is %q", row, file)
	}
}

// RULING L3b-c: the tracer polls os.path.exists(stop), which is false for a dangling link; Go's Lstat says it exists and
// skips the abort, so the tracer runs on to its 240 s deadline.
func TestGdtL3bADanglingLinkAtTheTracersStopPathIsNoStopFile(t *testing.T) {
	dir := t.TempDir()
	stop := filepath.Join(dir, "trace.stop")
	if err := os.Symlink(filepath.Join(dir, "nowhere"), stop); err != nil {
		t.Fatal(err)
	}
	traceAbort(map[string]any{"readahead_trace_stop": stop})
	if _, err := os.Lstat(stop + ".abort"); err != nil {
		t.Errorf("no abort: %v", err)
	}
}
