package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/ports"
	"frostline/ports/fake"
)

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
	s.Jobs = &fake.Runtime{StartFn: func(ports.RunAs, ports.Job) (ports.Started, error) {
		close(began)
		return ports.Started{}, nil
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
