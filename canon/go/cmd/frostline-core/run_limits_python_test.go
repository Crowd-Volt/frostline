package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/domain/limits"
	"frostline/domain/model"
)

func limitLine(name, extra string) string {
	return "frostline-limit-hit name=" + name + " lane=lab2 pid=41 proc=App " + extra + "\n"
}

func writeFile(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// fixtureUnit is the launch unit the fixture session's record names.
const fixtureUnit = "ios-linux-app-h85-I-20261211T120000Z-0a0a0a"

// runFixture is a state folder with a run, its app record and a live device's frames folder.
func runFixture(t *testing.T) (state, run, app, frames string) {
	t.Helper()
	state = t.TempDir()
	run = filepath.Join(state, "runs", "agent-1")
	app = filepath.Join(state, "demoapp-launch", "r", "run-1")
	frames = filepath.Join(state, "demoapp-launch", "p", "prefix", "frames")
	filler := strings.Repeat("ordinary app log line, nothing to see here\n", 2600) // about 108 KiB (REVIEW-1568-r2)
	// the probe: a breach only before 108 KiB of log, a later hit, and a last line that is not whole yet (not read)
	writeFile(t, filepath.Join(app, "stderr.log"), "boot\n"+limitLine("view-service-hid-slots", "value=3 limit=2 n=1 t_us=10")+filler+
		limitLine("live-scenes", "value=8 limit=6 action=refused n=2 t_us=20")+"frostline-limit-hit name=objc-thread-scan-snapshot n=1")
	writeFile(t, filepath.Join(app, "server.log"), limitLine("workloop-table", "value=64 limit=64 n=3 t_us=5"))
	writeFile(t, filepath.Join(app, "a001-compile.stderr"), limitLine("scene-layers", "n=1")) // build steps: skipped
	writeFile(t, filepath.Join(app, "extra.out"), limitLine("metal-drawable-pool", "action=high-water value=12 limit=16"))
	writeFile(t, filepath.Join(app, "gen-2", "stderr.log"), limitLine("live-scenes", "pid=77 proc=App2 n=1 t_us=5"))
	writeFile(t, filepath.Join(run, "run-sh.log"), limitLine("custom-bound", "lane=lab9 n=4"))
	writeFile(t, filepath.Join(run, "frames-logs", "lsd.stderr"), limitLine("guest-confinement-setup", "proc=lsd value=77"))
	writeFile(t, filepath.Join(frames, "lsd.stderr"), limitLine("guest-confinement-setup", "proc=lsd value=13"))
	writeFile(t, filepath.Join(frames, "cfprefsd.stderr"), limitLine("ulock-waiter-table", "n=2"))
	writeFile(t, filepath.Join(app, "result.json"), `{"cgroup":{"files":{"memory.peak":"900","memory.max":"1000","memory.events":"low 0\noom_kill 0\n","pids.peak":4,"pids.max":"max","pids.events":"max 3\n"}}}`)
	// the session's own controller (of the unit its record names) holds the stop record; a controller launch.stdout names, and a
	// record in the run folder, are the device's to write and never read
	ctl := filepath.Join(state, "controller-runs", "app-h85-I-20261211T120000Z-0a0a0a")
	writeFile(t, filepath.Join(ctl, "unit-cgroup.json"), `{"cgroup":{"files":{"memory.events":"oom_kill 2\n","memory.peak":"5","memory.max":"6"}}}`)
	decoy := filepath.Join(state, "controller-runs", "app-h85-I-20261211T120000Z-0d0d0d")
	writeFile(t, filepath.Join(decoy, "unit-cgroup.json"), `{"cgroup":{"files":{"memory.events":"oom_kill 9\n","pids.events":"max 9\n"}}}`)
	writeFile(t, filepath.Join(run, "unit-cgroup.json"), `{"cgroup":{"files":{"memory.events":"oom_kill 8\n","pids.events":"max 8\n"}}}`)
	writeFile(t, filepath.Join(run, "run", "launch.stdout"), "x\n"+`{"controller": "`+decoy+`"}`+"\n")
	// a link is never read, whatever it points at: outside the state folder, or a file inside it (as frostline_runs)
	outside := filepath.Join(t.TempDir(), "secret.log")
	writeFile(t, outside, limitLine("app-descriptors", "n=5"))
	if err := os.Symlink(outside, filepath.Join(app, "linked.log")); err != nil {
		t.Fatal(err)
	}
	inside := filepath.Join(state, "elsewhere", "inner.log")
	writeFile(t, inside, limitLine("unit-pids", "n=7"))
	// relative links: RESOLVE_BENEATH alone would follow them, so only the no-links rule keeps them out
	if err := os.Symlink(filepath.Join("..", "..", "..", "elsewhere", "inner.log"), filepath.Join(app, "inner-link.log")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join("..", "..", "..", "elsewhere"), filepath.Join(app, "gen-9")); err != nil {
		t.Fatal(err)
	}
	return state, run, app, frames
}

// RunLimits and Aggregate answer as frostline_runs.run_limits does on a whole run (no cache): which logs, which lines,
// the cgroup records, and the hit that 108 KiB of later log lines would have hidden from a tail read.
func TestRunLimitsMatchThePythonReader(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	state, run, app, frames := runFixture(t)
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "run_limits_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"), run, app, frames, fixtureUnit)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir(), "FROSTLINE_STATE="+state)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var py any
	if jerr := json.Unmarshal(raw, &py); jerr != nil {
		t.Fatal(jerr)
	}
	res, err := hostfacts.Host{State: state}.RunLimits(t.Context(), run, fixtureUnit, model.NewGuestPath(app), model.NewGuestPath(frames), ownUID(), nil)
	if err != nil || res.Partial {
		t.Fatal(err, res.Partial)
	}
	got := limits.Aggregate(res.Rows)
	if !reflect.DeepEqual(asJSON(t, got), py) {
		t.Fatalf("entries:\n go %v\n py %v", asJSON(t, got), py)
	}
	names := make([]string, 0, len(got))
	for _, e := range got {
		names = append(names, e.Name)
	}
	if len(got) < 8 {
		t.Fatalf("the fixture's limits were not all found: %v", names)
	}
	hits, note, present := limits.Status(got)
	if !present || hits == 0 || note == nil {
		t.Fatalf("no hit reported: %d %v", hits, note)
	}
	probe := false
	stop := map[string]bool{} // the stop record's rows: the session's own controller's, never the decoy's or the run folder's
	for _, e := range got {
		probe = probe || e.Name == "view-service-hid-slots" && e.Hit
		if e.Log != nil && *e.Log == "unit-cgroup.json" {
			stop[e.Name] = true
		}
	}
	if !stop["unit-memory"] || stop["unit-pids"] {
		t.Fatalf("the stop record read is not the session's own: %v", asJSON(t, got))
	}
	if !probe {
		t.Fatalf("the hit before 108 KiB of log is lost: %v", names)
	}
	for _, e := range got {
		if e.Name == "app-descriptors" || e.Name == "unit-pids" && e.Proc != nil && *e.Proc == "App" {
			t.Fatal("a log behind a link was read")
		}
		if e.Name == "objc-thread-scan-snapshot" {
			t.Fatal("a line that is not whole was read")
		}
	}
}

// Paths outside the state folder are not read at all.
func TestRunLimitsReadNothingOutsideTheState(t *testing.T) {
	t.Parallel()
	state, run, app, frames := runFixture(t)
	h := hostfacts.Host{State: filepath.Join(state, "runs")} // the app record and frames are now outside it
	res, err := h.RunLimits(t.Context(), run, fixtureUnit, model.NewGuestPath(app), model.NewGuestPath(frames), ownUID(), nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range res.Rows {
		if r.File != "run-sh.log" && r.File != "lsd.stderr" {
			t.Fatalf("read %s outside the state folder", r.File)
		}
	}
	// a link anywhere on the way (here the prefix folder of a guest-writable frames path) is not followed: frostline_runs
	// follows it, the core does not, so the guest cannot point the scan at another folder of the state
	linked := filepath.Join(filepath.Dir(filepath.Dir(frames)), "prefix-link")
	if lerr := os.Symlink("prefix", linked); lerr != nil {
		t.Fatal(lerr)
	}
	res, err = hostfacts.Host{State: state}.RunLimits(t.Context(), "", "", model.GuestPath{}, model.NewGuestPath(filepath.Join(linked, "frames")), ownUID(), nil)
	if err != nil || len(res.Rows) != 0 {
		t.Fatalf("read through a linked folder: %v %v", res.Rows, err)
	}
	if _, err := (hostfacts.Host{State: "relative"}).RunLimits(t.Context(), run, fixtureUnit, model.NewGuestPath(app), model.NewGuestPath(frames), ownUID(), nil); err == nil {
		t.Fatal("a relative state folder was accepted")
	}
}

func ownUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // the test's own uid
