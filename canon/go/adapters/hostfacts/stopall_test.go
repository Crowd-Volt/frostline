package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// withdrawBox is the fixture of `down --all`'s withdrawal: d1 and d4 have a refill request (d4 no epoch yet), d2 has none, and
// d3's request is under a pool lock another holder keeps past the wait. It answers the state and closes the holder at cleanup.
func withdrawBox(t *testing.T) string {
	t.Helper()
	b := newStopBox(t)
	for dev, files := range map[string]map[string]string{
		"d1": {"pool-refill.json": `{"epoch": 3}`, "pool-epoch": "3"},
		"d2": {"pool-epoch": "5"},
		"d3": {"pool-refill.json": `{"epoch": 7}`, "pool-epoch": "7"},
		"d4": {"pool-refill.json": `{}`},
	} {
		for name, text := range files {
			mustWrite(t, filepath.Join(b.agent(), "devices", dev, name), text)
		}
	}
	held, err := os.OpenFile(filepath.Join(b.agent(), "devices", "d3", "pool.lock"), os.O_RDWR|os.O_CREATE, 0o600) //nolint:gosec // the fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = held.Close() })
	if err := syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil { //nolint:gosec // an fd
		t.Fatal(err)
	}
	return b.state
}

// withdrawFiles is what the withdrawal left in each device folder: the request (there or not) and the epoch.
func withdrawFiles(t *testing.T, state string) map[string]any {
	t.Helper()
	out := map[string]any{}
	devs, _ := filepath.Glob(filepath.Join(state, "frostline-agent", "devices", "*"))
	for _, dir := range devs {
		row := map[string]any{}
		if _, err := os.Stat(filepath.Join(dir, "pool-refill.json")); err == nil {
			row["request"] = true
		}
		if b, err := os.ReadFile(filepath.Join(dir, "pool-epoch")); err == nil { //nolint:gosec // the fixture
			row["epoch"] = string(b)
		}
		names, _ := filepath.Glob(filepath.Join(dir, ".pool-epoch.*"))
		if len(names) > 0 {
			row["temporary"] = len(names)
		}
		out[filepath.Base(dir)] = row
	}
	return out
}

// `down --all` withdraws the refills Python's _pool_withdraw_all withdrew on the same fixture, leaves the same files and epochs,
// and leaves a device whose lock stays held as it is (testdata/stop_withdraw_golden.json, recorded before L4 deleted it).
func TestAllBeginWithdrawsWhatPythonWithdrew(t *testing.T) {
	state := withdrawBox(t)
	s := &Stopper{State: state, LockWait: 200 * time.Millisecond}
	got, err := s.AllBegin(t.Context(), ports.RunAs{Solo: true})
	if err != nil {
		t.Fatal(err)
	}
	var withdrawn any
	if err = json.Unmarshal(got.Withdrawn, &withdrawn); err != nil {
		t.Fatal(err)
	}
	gotAll := map[string]any{"withdrawn": withdrawn, "files": withdrawFiles(t, state)}
	raw, err := os.ReadFile(filepath.Join("testdata", "stop_withdraw_golden.json"))
	if err != nil {
		t.Fatal(err)
	}
	var want map[string]any
	if err := json.Unmarshal(raw, &want); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(gotAll, want) {
		g, _ := json.Marshal(gotAll)
		t.Errorf("go %s\npython %s", g, raw)
	}
}

// A request the withdrawal could not remove (a refill took it between the listing and the lock; here a folder in its place) is
// not named, and its device's epoch is bumped all the same, as Python's suppressed unlink did.
func TestAllBeginNamesOnlyTheRequestsItRemoved(t *testing.T) {
	b := newStopBox(t)
	mustWrite(t, filepath.Join(b.agent(), "devices", "d1", "pool-refill.json", "x"), "")
	mustWrite(t, filepath.Join(b.agent(), "devices", "d1", "pool-epoch"), "4")
	if err := os.MkdirAll(filepath.Join(b.agent(), "devices", "d2", "pool-refill.json"), 0o700); err != nil { // empty: unlink refuses it too
		t.Fatal(err)
	}
	got, err := (&Stopper{State: b.state, LockWait: 200 * time.Millisecond}).AllBegin(t.Context(), ports.RunAs{Solo: true})
	if err != nil {
		t.Fatal(err)
	}
	if string(got.Withdrawn) != "[]" {
		t.Fatalf("withdrawn %s", got.Withdrawn)
	}
	for dev, want := range map[string]string{"d1": "5", "d2": "1"} {
		if epoch, _ := os.ReadFile(filepath.Join(b.agent(), "devices", dev, "pool-epoch")); string(epoch) != want { //nolint:gosec // the fixture
			t.Fatalf("%s epoch %q", dev, epoch)
		}
	}
}
