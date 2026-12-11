package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/domain/lifecycle"
)

const testUnit = "ios-linux-app-h85-I-20261204T185218Z-1a3517"

func writeFile(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// TestUsageOfALiveDevice: a running device's row reads its launch unit's counters now (the files lab 6 showed on 4.38.19).
func TestUsageOfALiveDevice(t *testing.T) {
	root := t.TempDir()
	u := &Usage{State: filepath.Join(root, "state"), UID: 1000, cgroup: filepath.Join(root, "cg")}
	dir := filepath.Join(u.cgroup, "user.slice", "user-1000.slice", "user@1000.service", "app.slice", testUnit+".service")
	writeFile(t, filepath.Join(dir, "cpu.stat"), "usage_usec 11444213\nuser_usec 7222014\n")
	writeFile(t, filepath.Join(dir, "memory.current"), "891764736\n")
	writeFile(t, filepath.Join(dir, "memory.peak"), "898232320\n")
	writeFile(t, filepath.Join(dir, "cpu.pressure"), "some avg10=0.01 avg60=0.02 avg300=0.00 total=58555\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
	now := time.Unix(1_000_100, 0)
	got, err := json.Marshal(u.Device(lifecycle.UsageOf{Unit: testUnit, Up: 1_000_000, Live: true}, now))
	want := `{"up_s":100,"cpu_s":11.4,"mem_bytes":891764736,"mem_peak_bytes":898232320,"cpu_wait_s":0.1,"source":"live"}`
	if err != nil || string(got) != want {
		t.Fatalf("usage = %s, want %s", got, want)
	}
	// a record that names anything but a launch unit is never read as a cgroup path
	for _, unit := range []string{"../../../etc", testUnit + "/..", "frostline-core", ""} {
		if use := u.Device(lifecycle.UsageOf{Unit: unit, Up: 1_000_000, Live: true}, now); use != nil {
			t.Fatalf("unit %q read as %v", unit, use)
		}
	}
	// a unit that is not running has no live usage
	if use := u.Device(lifecycle.UsageOf{Unit: "ios-linux-app-h85-I-20261204T185218Z-ffffff", Up: 1, Live: true}, now); use != nil {
		t.Fatalf("a stopped unit read as live: %v", use)
	}
}

// TestUsageOfAnEndedDevice: an ended device's row reads the counters its unit's stop hook kept in the controller the launcher
// named, and only a regular file under the state folder.
func TestUsageOfAnEndedDevice(t *testing.T) {
	root := t.TempDir()
	u := &Usage{State: filepath.Join(root, "state"), UID: ownUID(), cgroup: filepath.Join(root, "cg")}
	run := filepath.Join(u.State, "runs", "agent-x")
	ctl := filepath.Join(u.State, "controller-runs", "c1")
	writeFile(t, filepath.Join(run, "run", "launch.stdout"), "noise\n"+`{"controller": "`+ctl+`", "unit": "u"}`+"\n")
	writeFile(t, filepath.Join(ctl, "unit-cgroup.json"),
		`{"service_result":"success","cgroup":{"unit":"u","files":{"cpu.stat":"usage_usec 52000000\n","memory.peak":"912000000\n","memory.events":"oom_kill 0\n"}}}`)
	doc := lifecycle.UsageOf{Run: run, Up: 100, Ended: 400, Unit: testUnit}
	got, err := json.Marshal(u.Device(doc, time.Unix(9_999, 0)))
	if want := `{"up_s":300,"cpu_s":52,"mem_peak_bytes":912000000,"source":"stopped"}`; err != nil || string(got) != want {
		t.Fatalf("usage = %s, want %s (an ended device has no current memory)", got, want)
	}
	// a controller outside the state folder, or a stop record that is a link, is not read
	outside := filepath.Join(root, "elsewhere")
	writeFile(t, filepath.Join(outside, "unit-cgroup.json"), `{"cgroup":{"files":{"cpu.stat":"usage_usec 1\n"}}}`)
	writeFile(t, filepath.Join(run, "run", "launch.stdout"), `{"controller": "`+outside+`"}`+"\n")
	if use := u.Device(doc, time.Unix(9_999, 0)); use != nil {
		t.Fatalf("a controller outside the state folder was read: %v", use)
	}
	if err := os.Symlink(filepath.Join(outside, "unit-cgroup.json"), filepath.Join(run, "unit-cgroup.json")); err != nil {
		t.Fatal(err)
	}
	if use := u.Device(doc, time.Unix(9_999, 0)); use != nil {
		t.Fatalf("a linked stop record was read: %v", use)
	}
	if use := u.Device(lifecycle.UsageOf{Run: "/etc", Up: 1, Ended: 2}, time.Unix(9, 0)); use != nil {
		t.Fatalf("a run outside the state folder was read: %v", use)
	}
}
