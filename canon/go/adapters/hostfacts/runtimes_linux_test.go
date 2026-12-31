package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"frostline/domain/lifecycle"
)

// runtimeKit is a kit folder holding the checkout's 26.5 and 27.2 descriptors, an opt-in copy of 26.5 moved to 99.0, and a file
// that is not a descriptor.
func runtimeKit(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "runtimes")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		t.Fatal(err)
	}
	src := filepath.Join("..", "..", "..", "stack", "runtimes")
	for _, name := range []string{"ios-26.5-23F77.json", "ios-27.2-24B8117.json", "version-audit-baseline.json"} {
		raw, err := os.ReadFile(filepath.Join(src, name)) //nolint:gosec // the checkout's own descriptors
		if err != nil {
			t.Fatal(err)
		}
		writeFile(t, filepath.Join(dir, name), string(raw))
	}
	raw, _ := os.ReadFile(filepath.Join(src, "ios-26.5-23F77.json")) //nolint:gosec // the checkout's own descriptor
	doc := map[string]any{}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	rt, ok := doc["runtime"].(map[string]any)
	if !ok {
		t.Fatal("the 26.5 descriptor has no runtime object")
	}
	doc["key"], doc["status"], doc["default"] = "ios-99.0-99Z99", "opt-in", false
	rt["version"], rt["build"], rt["cache_key"] = "99.0", "99Z99", "ios-99.0-99Z99-arm64"
	fake, _ := json.Marshal(doc)
	writeFile(t, filepath.Join(dir, "ios-99.0-99Z99.json"), string(fake))
	return home
}

func testsOf(rts []lifecycle.Runtime) string {
	out := ""
	for i := range rts {
		if rts[i].Tests {
			out += rts[i].Version + " "
		}
	}
	return out
}

func derivedOf(rts []lifecycle.Runtime) map[string]bool {
	out := map[string]bool{}
	for i := range rts {
		out[rts[i].SetupKey] = rts[i].Derived
	}
	return out
}

// ReadRuntimes lists the kit's descriptors default first and marks what machine.json derived: the default with any derive, an
// opt-in runtime only with its runtimes[] entry of the same kit recipe; a kit change that left the entry behind is not derived.
func TestReadRuntimesMarksWhatThisStateDerived(t *testing.T) {
	t.Parallel()
	home, state := runtimeKit(t), t.TempDir()
	rts, err := ReadRuntimes(home, state)
	if err != nil || len(rts) != 3 {
		t.Fatalf("%v %+v", err, rts)
	}
	if r := rts[0]; !r.Default || r.Version != "26.5" || r.Build != "23F77" || r.SetupKey != "ios-26.5-23F77-arm64" || r.Status != "complete" {
		t.Fatalf("default first: %+v", r)
	}
	if r := rts[1]; r.Key != "ios-27.2-24B8117" || r.Status != "opt-in" || rts[2].Status != "opt-in" {
		t.Fatalf("then by key: %+v", rts)
	}
	if d := derivedOf(rts); d["ios-26.5-23F77-arm64"] || d["ios-99.0-99Z99-arm64"] {
		t.Fatalf("no machine.json: nothing derived: %v", d)
	}
	for _, tc := range []struct {
		machine, tests   string
		dflt, opt, other bool
	}{
		{`{"kit_recipe_sha256":"aa"}`, "", true, false, false},
		{`{"kit_recipe_sha256":"aa","runtimes":{"ios-99.0-99Z99-arm64":{"kit_recipe_sha256":"aa"}}}`, "", true, true, false},
		{`{"kit_recipe_sha256":"aa","derived":{"additions-xct":{}},"runtimes":{"ios-99.0-99Z99-arm64":{"kit_recipe_sha256":"aa","derived":{"font":{}}}}}`,
			"26.5 ", true, true, false},
		{`{"kit_recipe_sha256":"aa","runtimes":{"ios-99.0-99Z99-arm64":{"kit_recipe_sha256":"aa","derived":{"additions-xct":{}}}}}`, "99.0 ", true, true, false},
		{`{"kit_recipe_sha256":"bb","runtimes":{"ios-99.0-99Z99-arm64":{"kit_recipe_sha256":"aa","derived":{"additions-xct":{}}}}}`, "", true, false, false},
		{`not json`, "", false, false, false},
	} {
		writeFile(t, filepath.Join(state, "machine.json"), tc.machine)
		rts, _ := ReadRuntimes(home, state)
		d := derivedOf(rts)
		if d["ios-26.5-23F77-arm64"] != tc.dflt || d["ios-99.0-99Z99-arm64"] != tc.opt || d["ios-27.2-24B8117-arm64"] != tc.other {
			t.Fatalf("%s: %v", tc.machine, d)
		}
		if got := testsOf(rts); got != tc.tests {
			t.Fatalf("%s: tests run on %q, want %q", tc.machine, got, tc.tests)
		}
	}
}

// Where an account's state is the machine's shared store, only root sets an iOS up: each runtime then names root's installer, by the folder
// that outlives an update. An account with files of its own, and root itself, have none.
func TestWhereRootKeepsTheIOSFiles(t *testing.T) {
	t.Parallel()
	const installer = "/opt/frostline/install/install.sh"
	for _, c := range []struct {
		home, state, want string
		uid               int
	}{
		{"/opt/frostline-kits/4.40.1-0123456789ab", sharedState, installer, 1000},
		{"/opt/frostline", sharedState + "/", installer, 1000},
		{"/opt/frostline", "/home/a/.local/state/frostline", "", 1000},
		{"/opt/frostline", sharedState, "", 0},
		{"", sharedState, "", 1000},
	} {
		if got := rootsInstaller(c.home, c.state, c.uid); got != c.want {
			t.Errorf("%q %q %d: %q, want %q", c.home, c.state, c.uid, got, c.want)
		}
	}
	home := runtimeKit(t)
	rts, err := ReadRuntimes(home, sharedState)
	if err != nil || len(rts) == 0 {
		t.Fatalf("%v %v", err, rts)
	}
	for i := range rts {
		if want := rootsInstaller(home, sharedState, os.Geteuid()); rts[i].Installer != want {
			t.Errorf("%s: %q, want %q", rts[i].Key, rts[i].Installer, want)
		}
	}
}

// The read follows no link and opens nothing but a regular file, and lists only the catalog's ios-*.json
// names. A descriptor that is a symlink (to a valid descriptor) is not listed; a machine.json that is a FIFO answers at once,
// nothing derived, instead of blocking the up; a descriptor-shaped file named outside ios-* is not listed.
func TestReadRuntimesFollowsNoLinkAndReadsOnlyRegularFiles(t *testing.T) {
	t.Parallel()
	home, state := runtimeKit(t), t.TempDir()
	dir := filepath.Join(home, "stack", "runtimes")
	if err := os.Rename(filepath.Join(dir, "ios-99.0-99Z99.json"), filepath.Join(home, "elsewhere.json")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(home, "elsewhere.json"), filepath.Join(dir, "ios-99.0-99Z99.json")); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(home, "elsewhere.json")) //nolint:gosec // the test's own temp file
	if err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(dir, "other-98.0.json"), string(raw))
	if err := syscall.Mkfifo(filepath.Join(state, "machine.json"), 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan []lifecycle.Runtime, 1)
	go func() {
		rts, _ := ReadRuntimes(home, state)
		done <- rts
	}()
	select {
	case rts := <-done:
		if len(rts) != 2 || rts[0].Key != "ios-26.5-23F77" || rts[1].Key != "ios-27.2-24B8117" {
			t.Fatalf("the linked and the misnamed descriptor are listed: %+v", rts)
		}
		if d := derivedOf(rts); d["ios-26.5-23F77-arm64"] {
			t.Fatalf("a FIFO machine.json derived something: %v", d)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("ReadRuntimes blocked on a FIFO machine.json")
	}
}

// The kit's own descriptors say which phones an iOS runs: Apple's iOS for the folding iPhone runs that phone alone, the ordinary
// build of the same number runs every other one, and the default says nothing, so it runs what its version runs.
func TestReadRuntimesCarriesThePhonesAnIOSRuns(t *testing.T) {
	t.Parallel()
	rts, err := ReadRuntimes(filepath.Join("..", "..", ".."), t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	runs := map[string][2]bool{}
	for i := range rts {
		r := &rts[i]
		runs[r.Name()] = [2]bool{r.Runs("iPhone19,4"), r.Runs("iPhone18,1")}
	}
	for name, want := range map[string][2]bool{"26.5": {true, true}, "27.2": {false, true}, "27.2-duo": {true, false}} {
		if got, ok := runs[name]; !ok || got != want {
			t.Fatalf("%s: runs the folding phone, another: %v (listed %v), want %v", name, got, ok, want)
		}
	}
}
