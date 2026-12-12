package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/ports"
)

// Python -> Go differences of the teardown layer (L3a), pinned as Go does them. Items L3a-a .. L3a-f and L3a-h; L3a-g is a
// ruling (stopfinish_gdt_l3a_ruling_test.go).

// gdtL3aFinish runs Finish over the fixture with --wait asked or not, the down started `took` seconds ago.
func gdtL3aFinish(t *testing.T, s *Stopper, b *tdBox, wait bool, took float64) (ports.Teardown, error) {
	t.Helper()
	now := epochS(b.now)
	return s.Finish(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Wait: wait, Timeout: 240}, "s1",
		&ports.StopFinish{Started: now - took, Deadline: now + 60})
}

// L3a-a: a cgroup.procs that holds something that is not a pid counts as no process at all (the whole file); Python's int()
// raised an uncaught ValueError and crashed the step.
func TestAnUnreadableCgroupProcsListCountsAsNoProcess(t *testing.T) {
	group := t.TempDir()
	mustWrite(t, filepath.Join(group, "cgroup.procs"), "garbage\n")
	mustWrite(t, filepath.Join(group, "half", "cgroup.procs"), "7\nnot-a-pid\n9\n") // the pids before and after it go too
	mustWrite(t, filepath.Join(group, "good", "cgroup.procs"), "41\n42\n")
	if got := pids(group); len(got) != 2 || got[0] != 41 || got[1] != 42 {
		t.Errorf("pids %v, want [41 42]", got)
	}
}

// L3a-b: the secrets sweep leaves a dot file alone, old as it is; Python's pathlib glob('*.json') matched it and deleted it.
func TestTheSecretsSweepKeepsAnOldDotFile(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	dir := filepath.Join(b.state, "secrets")
	old := b.now.Add(-11 * time.Minute)
	for _, name := range []string{".hidden.json", "plain.json"} {
		mustWrite(t, filepath.Join(dir, name), "{}")
		if err := os.Chtimes(filepath.Join(dir, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	s, _, _ := b.stopper()
	s.sweepSecrets()
	if _, err := os.Stat(filepath.Join(dir, ".hidden.json")); err != nil {
		t.Errorf("an old dot file was swept: %v", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "plain.json")); err == nil {
		t.Errorf("an old payload was kept")
	}
}

// L3a-c: the sweep removes an old EMPTY directory named *.json (os.Remove), and keeps one that holds something; Python's
// unlink failed on either.
func TestTheSecretsSweepRemovesAnOldEmptyDirectoryNamedJSON(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	dir := filepath.Join(b.state, "secrets")
	old := b.now.Add(-11 * time.Minute)
	for _, name := range []string{"empty.json", "full.json"} {
		if err := os.MkdirAll(filepath.Join(dir, name), 0o750); err != nil {
			t.Fatal(err)
		}
	}
	mustWrite(t, filepath.Join(dir, "full.json", "inside"), "x")
	for _, name := range []string{"empty.json", "full.json"} {
		if err := os.Chtimes(filepath.Join(dir, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	s, _, _ := b.stopper()
	s.sweepSecrets()
	if _, err := os.Stat(filepath.Join(dir, "empty.json")); err == nil {
		t.Errorf("an old empty directory named *.json was kept")
	}
	if _, err := os.Stat(filepath.Join(dir, "full.json", "inside")); err != nil {
		t.Errorf("a directory with a file in it was emptied: %v", err)
	}
}

// L3a-d (judged INTENDED, see the report): an app.stdout whose first line is blank names no app run, so a launch that never
// reached its first screen and recorded no app run is verified clean. Python read the blank as Path('.'), which it then dropped
// as older than t_up in the usual case (it answered unverified only when the working folder's mtime was newer).
func TestABlankFirstLineOfAppStdoutNamesNoAppRun(t *testing.T) {
	b := tdFixture(t)
	delete(b.record, "ready_at")
	delete(b.record, "app_run")
	b.build(t)
	ctl := filepath.Join(b.state, "controller-runs", "app-h85-I-"+strings.TrimPrefix(tdUnit, "ios-linux-app-h85-I-")) // the unit's own
	mustWrite(t, filepath.Join(ctl, "app.stdout"), "\n"+b.appRun()+"\n")
	s, _, _ := b.stopper()
	got, err := gdtL3aFinish(t, s, b, false, 1)
	if err != nil {
		t.Fatal(err)
	}
	out := plainReport(t, got.Report)
	res, _ := out["shutdown_resources"].(map[string]any)
	identity, _ := res["shared_cache_identity"].(string)
	if out["teardown"] != "complete" || res["cleanup_verified"] != true || !strings.HasPrefix(identity, "none:") {
		t.Errorf("teardown %v, resources %v", out["teardown"], res)
	}
}

// L3a-e: a record whose t_up is null is read as a record with no t_up (the app run is then older than it, so it is ignored and
// the receipt cannot be checked: unverified); Python's `s.get('t_up', inf) - 2` raised TypeError on the null.
func TestANullTUpIsReadAsNoTUp(t *testing.T) {
	var answers [2]map[string]any
	for i, edit := range []func(b *tdBox){func(b *tdBox) { b.record["t_up"] = nil }, func(b *tdBox) { delete(b.record, "t_up") }} {
		b := tdFixture(t)
		edit(b)
		b.build(t)
		s, _, _ := b.stopper()
		got, err := gdtL3aFinish(t, s, b, false, 1)
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		answers[i] = plainReport(t, got.Report)
	}
	res, _ := answers[0]["shutdown_resources"].(map[string]any)
	if answers[0]["teardown"] != "unverified" || !strings.Contains(strings.Join(gdtL3aStrings(res["errors"]), ","), unverifiedReceipt) {
		t.Errorf("null t_up: teardown %v, resources %v", answers[0]["teardown"], res)
	}
	if answers[0]["teardown"] != answers[1]["teardown"] || answers[0]["message"] != answers[1]["message"] {
		t.Errorf("null t_up %v, no t_up %v", answers[0]["teardown"], answers[1]["teardown"])
	}
}

func gdtL3aStrings(v any) []string {
	var out []string
	list, _ := v.([]any)
	for _, x := range list {
		s, _ := x.(string)
		out = append(out, s)
	}
	return out
}

// L3a-f: the prefix wait fails the whole finish on a pidfd_open error other than "no such process" (here EINVAL: a pid that
// cannot be one); Python's wait failed only when its process query did.
func TestThePrefixWaitFailsOnAPidfdErrorThatIsNotNoSuchProcess(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	s.Procs = func(context.Context) ([]lifecycle.DeviceProc, error) {
		return []lifecycle.DeviceProc{{PID: -1, Folder: b.prefix()}}, nil
	}
	_, err := gdtL3aFinish(t, s, b, true, 1)
	if err == nil || !strings.Contains(err.Error(), "pidfd_open") {
		t.Fatalf("err %v, want a pidfd_open failure", err)
	}
}

// L3a-f: Python's ps call had a 5 s bound of its own; Go reads /proc in-process and passes the request's context as it is, so a
// query that hangs ends with that context. (Whether it also gets a bound of its own is not pinned: adding one is fine.)
func TestAHungPrefixQueryEndsWithTheCallersContext(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	s.Procs = func(ctx context.Context) ([]lifecycle.DeviceProc, error) {
		<-ctx.Done()
		return nil, ctx.Err()
	}
	ctx, cancel := context.WithCancel(t.Context())
	time.AfterFunc(50*time.Millisecond, cancel)
	now := epochS(b.now)
	_, err := s.Finish(ctx, ports.RunAs{Device: "d1"}, ports.StopSpec{Wait: true, Timeout: 240}, "s1",
		&ports.StopFinish{Started: now, Deadline: now + 60})
	if err == nil || !strings.Contains(err.Error(), "the device processes") {
		t.Fatalf("err %v, want the hung query's failure", err)
	}
}

// L3a-h: a whole number of seconds is written as 2 and 0, where Python printed 2.0 and 0.0 (readers of the JSON see the same
// number; a text diff does not).
func TestWholeSecondsAreWrittenWithoutADecimalPoint(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	got, err := gdtL3aFinish(t, s, b, true, 2)
	if err != nil {
		t.Fatal(err)
	}
	if down, waited := string(got.Report["down_s"]), string(got.Report["waited_s"]); down != "2" || waited != "0" {
		t.Errorf("down_s %s, waited_s %s, want 2 and 0", down, waited)
	}
}

// L3a-g (NO-DIFF, review 1 measured it): a store error reading the replaced session's copy reads as "no copy". Python's
// run_session went through run_doc, which also answered None on a store error, so both answer the stop as superseded.
func TestAStoreErrorReadingTheReplacedSessionsCopyReadsAsNoCopy(t *testing.T) {
	b := tdFixture(t)
	b.record["id"] = "s2" // the device runs a newer session now
	b.build(t)
	s, _, _ := b.stopper()
	s.Stopped = func(context.Context, string) ([]byte, bool, error) {
		return nil, false, errors.New("store unavailable")
	}
	got, err := gdtL3aFinish(t, s, b, false, 1)
	if err != nil {
		t.Fatalf("a store error failed the stop: %v", err)
	}
	if rep := plainReport(t, got.Report); rep["superseded_by"] != "s2" || rep["already"] != true {
		t.Fatalf("the stop answered %v, want superseded by s2", rep)
	}
}
