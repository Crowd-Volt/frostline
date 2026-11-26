package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
)

func writeRelaunchRecord(t *testing.T, device model.DeviceID, doc map[string]any) string {
	t.Helper()
	state := t.TempDir()
	if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // owner-only state root for the pinned-directory check
		t.Fatal(err)
	}
	dir := filepath.Join(state, "frostline-agent")
	if device != "" {
		dir = filepath.Join(dir, "devices", string(device))
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	doc["id"], doc["boot_id"], doc["frames"], doc["run"], doc["t_up"], doc["supervisor_pid"] = "s1", "boot", "/frames", "/run", 12.5, 4242
	body, err := json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(dir, "session.json"), body, 0o600); err != nil {
		t.Fatal(err)
	}
	return state
}

func relaunchFailure(t *testing.T, state string, device model.DeviceID) *RelaunchError {
	t.Helper()
	_, err := ReadControlSession(context.Background(), state, uint32(os.Getuid()), device, book{}) //nolint:gosec // a process uid is not negative
	var failure *RelaunchError
	if !errors.As(err, &failure) {
		t.Fatalf("want a relaunch error, got %v", err)
	}
	if !errors.Is(err, ErrNoControlSession) {
		t.Fatalf("a relaunching session must still match ErrNoControlSession: %v", err)
	}
	return failure
}

func TestRelaunchingRecordIsLiveUntilTheCommandMarksItAbandoned(t *testing.T) {
	started := float64(time.Now().Add(-90*time.Second).UnixNano()) / 1e9
	for _, device := range []model.DeviceID{"", "fkr"} {
		live := relaunchFailure(t, writeRelaunchRecord(t, device, map[string]any{"state": "relaunching", "relaunch_t0": started}), device)
		if live.Abandoned {
			t.Errorf("device %q: no relaunch_abandoned field is a relaunch that is still running", device)
		}
		if age := time.Since(live.Started); age < 85*time.Second || age > 120*time.Second {
			t.Errorf("device %q: started %v ago, want about 90 s", device, age)
		}
		marked := map[string]any{"state": "relaunching", "relaunch_t0": started, "relaunch_abandoned": map[string]any{"t0": started, "phase": map[string]any{}, "at": started + 100}}
		if gone := relaunchFailure(t, writeRelaunchRecord(t, device, marked), device); !gone.Abandoned {
			t.Errorf("device %q: relaunch_abandoned in the record must read as abandoned", device)
		}
	}
}

func TestRelaunchRecordFieldsThatAreNotAnAbandonedMarkAreIgnored(t *testing.T) {
	for name, value := range map[string]any{"null": nil, "false": false, "number": 7, "string": "yes", "list": []int{1}} {
		doc := map[string]any{"state": "relaunching", "relaunch_t0": 1.0, "relaunch_abandoned": value}
		if relaunchFailure(t, writeRelaunchRecord(t, "", doc), "").Abandoned {
			t.Errorf("%s: only an object marks a relaunch abandoned", name)
		}
	}
	nostart := relaunchFailure(t, writeRelaunchRecord(t, "", map[string]any{"state": "relaunching"}), "")
	if !nostart.Started.IsZero() {
		t.Errorf("a record without relaunch_t0 has no start time: %v", nostart.Started)
	}
	// review of #1616 nit 1: a start time past the int64 nanosecond range (about year 2262) used to wrap to a negative age.
	for _, value := range []any{1e300, 1e12, 1e11, 9e9, 4e9, -5.0, 0.0} {
		failure := relaunchFailure(t, writeRelaunchRecord(t, "", map[string]any{"state": "relaunching", "relaunch_t0": value}), "")
		if !failure.Started.IsZero() {
			t.Errorf("relaunch_t0 %v is not a plausible Unix time and is left out: %v", value, failure.Started)
		}
		if strings.Contains(failure.Error(), "-") {
			t.Errorf("relaunch_t0 %v: message %q", value, failure.Error())
		}
	}
	if edge := relaunchFailure(t, writeRelaunchRecord(t, "", map[string]any{"state": "relaunching", "relaunch_t0": 3.9e9}), ""); edge.Started.IsZero() {
		t.Error("a start time just inside the bound is kept")
	}
}

// review of #1616 nit 2: a wrongly typed relaunch_t0 is advice that cannot be read, not a record that cannot be read.
func TestAWronglyTypedStartTimeDoesNotFailTheRecord(t *testing.T) {
	for name, value := range map[string]any{"string": "soon", "list": []int{1}, "object": map[string]any{"a": 1}, "bool": true, "null": nil} {
		doc := map[string]any{"state": "relaunching", "relaunch_t0": value, "relaunch_abandoned": map[string]any{"t0": 1.0}}
		failure := relaunchFailure(t, writeRelaunchRecord(t, "", doc), "")
		if !failure.Abandoned || !failure.Started.IsZero() {
			t.Errorf("%s: abandoned %v, started %v", name, failure.Abandoned, failure.Started)
		}
		ready := map[string]any{"state": "ready", "relaunch_t0": value}
		if _, err := ReadControlSession(context.Background(), writeRelaunchRecord(t, "", ready), uint32(os.Getuid()), "", book{}); err != nil { //nolint:gosec // a process uid is not negative
			t.Errorf("%s: a ready record with a mistyped relaunch_t0 must still read: %v", name, err)
		}
	}
}

func TestReadyAndOtherPhasesAreUnchangedByTheRelaunchMark(t *testing.T) {
	marked := map[string]any{"relaunch_abandoned": map[string]any{"t0": 1.0}}
	for _, phase := range []string{"ready", "failed", "starting"} {
		doc := map[string]any{"state": phase, "relaunch_abandoned": marked["relaunch_abandoned"]}
		state := writeRelaunchRecord(t, "", doc)
		_, err := ReadControlSession(context.Background(), state, uint32(os.Getuid()), "", book{}) //nolint:gosec // a process uid is not negative
		var failure *RelaunchError
		if errors.As(err, &failure) {
			t.Errorf("%s: only the relaunching phase is a relaunch error", phase)
		}
		if phase == "ready" && err != nil {
			t.Errorf("a ready record with a leftover mark still reads: %v", err)
		}
	}
}
