package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/internal/statelayout"
	"frostline/ports"
	"frostline/ports/fake"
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

// L3b-a: Python read launch.stdout with errors='replace', so one undecodable byte still taught the services; so does Go.
func TestGdtL3bALaunchOutputThatIsNotUTF8StillTeachesTheServices(t *testing.T) {
	row, file := gdtL3bLearn(t, func(p string) { mustWrite(t, p, "\xff\xfe junk\n"+gdtL3bLaunchLine) }, "")
	if row["state"] != "pending" || !strings.Contains(file, "com.demo") {
		t.Errorf("row %v, file %q", row, file)
	}
}

// L3b-a: Python read any size; the 16 MiB cap is intended (a launch's one line is short): a file over it teaches nothing.
func TestGdtL3bALaunchOutputOverSixteenMiBTeachesNothing(t *testing.T) {
	row, file := gdtL3bLearn(t, func(p string) {
		mustWrite(t, p, gdtL3bLaunchLine)
		if err := os.Truncate(p, learnedStdoutMax+10); err != nil { // sparse: no 16 MiB is written
			t.Fatal(err)
		}
	}, "")
	if row != nil || file != "" {
		t.Errorf("row %v, file %q", row, file)
	}
}

// L3b-b: Python's json.loads read NaN and Infinity; the row that holds one is dropped (it cannot be written back) and the other
// apps' rows stay. Python kept the NaN; root ruled to drop it.
func TestGdtL3bALearnedFileWithNaNKeepsTheOtherAppsRows(t *testing.T) {
	for _, bad := range []string{"NaN", "Infinity", "-Infinity"} {
		_, file := gdtL3bLearn(t, func(string) {},
			`{"com.bad": {"state": "on", "x": `+bad+`}, "com.other": {"state": "on"}}`)
		if strings.Contains(file, "com.bad") || !strings.Contains(file, "com.other") || !strings.Contains(file, "com.demo") {
			t.Errorf("%s: file %q", bad, file)
		}
	}
	// a NaN that is only text stays text
	_, file := gdtL3bLearn(t, func(string) {}, `{"com.other": {"why": "NaN \" Infinity"}}`)
	if !strings.Contains(file, `"NaN \" Infinity"`) {
		t.Errorf("file %q", file)
	}
}

// L3b-b: a row is answered as learned only if the file holds it. An overflowing number in another app's row is dropped alone;
// the row the stop learned is written. Python wrote Infinity; root ruled to drop such rows.
func TestGdtL3bAnAnsweredLearnedRowIsInTheFile(t *testing.T) {
	row, file := gdtL3bLearn(t, func(string) {}, `{"com.other": {"x": 1E400}, "com.keep": {"state": "on"}}`)
	if row == nil || !strings.Contains(file, "com.demo") || strings.Contains(file, "com.other") || !strings.Contains(file, "com.keep") {
		t.Errorf("answered %v, file %q", row, file)
	}
	// a write that cannot happen is not answered as learned
	b := newTailBox(t)
	mustWrite(t, filepath.Join(b.run, "run", "launch.stdout"), gdtL3bLaunchLine)
	s, _ := b.stopper(t, "")
	if err := os.RemoveAll(statelayout.AgentRoot(b.state)); err != nil {
		t.Fatal(err)
	}
	mustWrite(t, statelayout.AgentRoot(b.state), "a file where the folder should be")
	if row := s.learnServices(t.Context(), "d1", b.record(), false); row != nil {
		t.Errorf("answered %v with no file written", row)
	}
}

// L3b-c: the tracer polls os.path.exists(stop), false for a dangling link: the abort is written, and never through a link.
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

// L3b-c: a link at STOP.abort is not followed (O_NOFOLLOW): its target is not created.
func TestGdtL3bTheAbortMarkerIsNeverWrittenThroughALink(t *testing.T) {
	dir := t.TempDir()
	stop, target := filepath.Join(dir, "trace.stop"), filepath.Join(dir, "elsewhere")
	if err := os.Symlink(target, stop+".abort"); err != nil {
		t.Fatal(err)
	}
	traceAbort(map[string]any{"readahead_trace_stop": stop})
	if _, err := os.Lstat(target); err == nil {
		t.Error("the abort was written through the link")
	}
}

// L3b-c: a stop file that exists keeps the abort back.
func TestGdtL3bAStopFileThatExistsMeansNoAbort(t *testing.T) {
	dir := t.TempDir()
	stop := filepath.Join(dir, "trace.stop")
	mustWrite(t, stop, "")
	traceAbort(map[string]any{"readahead_trace_stop": stop})
	if _, err := os.Lstat(stop + ".abort"); err == nil {
		t.Error("an abort beside a stop file")
	}
}

// L3b-b (string row): a learned row that is not an object (the core never writes one) is replaced by the row the stop learns. Python
// left it alone on the not-pending branch (and answered an error on the pending one); the PR body lists it as intended difference 6.
func TestGdtL3bALearnedRowThatIsAStringIsReplacedByTheLearnedRow(t *testing.T) {
	b := newTailBox(t)
	learned := filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")
	mustWrite(t, learned, `{"com.demo": "junk", "com.other": {"state": "on"}}`)
	s, _ := b.stopper(t, "")
	row := s.learnServices(t.Context(), "d1", b.record(), false)
	if row["state"] != "pending" {
		t.Fatalf("answered %v", row)
	}
	raw, err := os.ReadFile(learned) //nolint:gosec // the fixture
	var all map[string]map[string]any
	if err != nil || json.Unmarshal(raw, &all) != nil {
		t.Fatalf("%v: %s", err, raw)
	}
	if all["com.demo"]["state"] != "pending" || all["com.other"]["state"] != "on" {
		t.Errorf("the file is %s", raw)
	}
}

// L3b-d: the pool policy refuses what Python's int() and float() accept beyond plain ASCII digits (underscores, other scripts'
// digits): the pool is off and the answer says why (the PR body's intended difference 4).
func TestGdtL3bAPoolPolicyWithUnderscoresOrUnicodeDigitsIsUnusable(t *testing.T) {
	for _, policy := range []string{"1_0", "2 1_0", "２", "2 ３０", "٣", "2 ٣٠"} {
		t.Run(policy, func(t *testing.T) {
			s, _ := newTailBox(t).stopper(t, "")
			got := s.poolConfig(map[string]string{"FROSTLINE_WARM_POOL": policy})
			why, _ := got["error"].(string)
			if got["size"] != 0 || !strings.Contains(why, "unusable") || got["from"] != "FROSTLINE_WARM_POOL" {
				t.Errorf("%q gave %v", policy, got)
			}
		})
	}
}

// L3b-f: in production (no Background hook) the order kick is started before the refill is requested and before the stop answers,
// so a refill that waits for the kick to have begun finds it. (Python ran the kick inline, before the refill, and put its result in
// the answer; Go's kick is a goroutine and its result is not in the answer.)
func TestGdtL3bTheOrderKickStartsBeforeTheRefillIsRequested(t *testing.T) {
	b := newTailBox(t)
	s, _ := b.stopper(t, "")
	began := make(chan struct{})
	finished := make(chan struct{})
	s.RuntimeStops = &fake.Runtime{KickFn: func(ports.RunAs, ports.StopSpec, string) (map[string]json.RawMessage, error) {
		close(began)
		return map[string]json.RawMessage{}, nil
	}}
	var sawKick bool
	s.Kit = &tdHelpers{start: func(ports.RunAs, string) {
		select {
		case <-began:
			sawKick = true
		case <-time.After(5 * time.Second):
		}
		close(finished)
	}}
	out := map[string]any{}
	epoch := 3
	s.tail(t.Context(), ports.RunAs{Device: "d1", Env: map[string]string{"FROSTLINE_WARM_POOL": "2"}}, ports.StopSpec{}, b.record(),
		tailIn{OK: true, PoolEpoch: &epoch}, out)
	<-finished
	if pool, _ := out["warm_pool"].(map[string]any); pool["requested"] == nil {
		t.Fatalf("no refill: %v", out)
	}
	if !sawKick {
		t.Error("the refill was requested before the kick began")
	}
	select {
	case <-began:
	case <-time.After(5 * time.Second):
		t.Error("the kick never ran")
	}
}

// R3-2: the stop's own app has a row that cannot be written back (a NaN). learnedAll drops it on read, so the stop sees no row for
// the app and learns it afresh (the row it writes is the only one in the file for the app). Were the row kept until the write,
// the stop would take it for a learned app, learn nothing, and the file would lose the row all the same. learnedWrite's own drop
// guards a row the stop built itself; this one guards what the stop reads.
func TestGdtR3AnUnwritableRowOfTheStopsOwnAppIsReadAsNoRow(t *testing.T) {
	row, file := gdtL3bLearn(t, func(string) {}, `{"com.demo": {"state": "on", "x": NaN}, "com.keep": {"state": "on"}}`)
	if row["state"] != "pending" || !strings.Contains(file, "com.demo") || strings.Contains(file, "NaN") || !strings.Contains(file, "com.keep") {
		t.Errorf("answered %v, file %q", row, file)
	}
}
