package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// relaunchFix is a host whose session store holds one record.
type relaunchFix struct {
	book  book
	state string
}

func writeRelaunchRecord(t *testing.T, device model.DeviceID, doc map[string]any) relaunchFix {
	t.Helper()
	doc["id"], doc["boot_id"], doc["frames"], doc["run"], doc["t_up"], doc["supervisor_pid"] = "s1", "boot", "/frames", "/run", 12.5, 4242
	body, err := json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	key := SoloSessionKey
	if device != "" {
		key = string(device)
	}
	return relaunchFix{state: t.TempDir(), book: book{sessions: map[string][]byte{key: body}}}
}

func relaunchFailure(t *testing.T, fix relaunchFix, device model.DeviceID) *RelaunchError {
	t.Helper()
	_, err := ReadControlSession(context.Background(), fix.state, uint32(os.Getuid()), device, fix.book) //nolint:gosec // a process uid is not negative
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
		fixReady := writeRelaunchRecord(t, "", ready)
		if _, err := ReadControlSession(context.Background(), fixReady.state, uint32(os.Getuid()), "", fixReady.book); err != nil { //nolint:gosec // a process uid is not negative
			t.Errorf("%s: a ready record with a mistyped relaunch_t0 must still read: %v", name, err)
		}
	}
}

func TestReadyAndOtherPhasesAreUnchangedByTheRelaunchMark(t *testing.T) {
	marked := map[string]any{"relaunch_abandoned": map[string]any{"t0": 1.0}}
	for _, phase := range []string{"ready", "failed", "starting"} {
		doc := map[string]any{"state": phase, "relaunch_abandoned": marked["relaunch_abandoned"]}
		fix := writeRelaunchRecord(t, "", doc)
		_, err := ReadControlSession(context.Background(), fix.state, uint32(os.Getuid()), "", fix.book) //nolint:gosec // a process uid is not negative
		var failure *RelaunchError
		if errors.As(err, &failure) {
			t.Errorf("%s: only the relaunching phase is a relaunch error", phase)
		}
		if phase == "ready" && err != nil {
			t.Errorf("a ready record with a leftover mark still reads: %v", err)
		}
	}
}

// The wait for the next picture is what `live` stands on. When the device goes, the resident refuses it as "unavailable" or does
// not answer at all (MEASURED: `live` ended with the resident's words, never with "relaunching"); the host's record knows why.
func TestAWaitForAPictureSaysWhyTheDeviceWent(t *testing.T) {
	for state, want := range map[string]ports.ReadKind{"relaunching": ports.ReadRelaunching, "ended": ports.ReadNoSession} {
		fix := writeRelaunchRecord(t, "dv", map[string]any{"state": state, "relaunch_t0": float64(time.Now().Unix())})
		o := observer{session: &ObservationSession{state: fix.state, uid: uint32(os.Getuid()), device: "dv", owners: fix.book}} //nolint:gosec // uid
		var read *ports.ReadError
		if err := o.AwaitPresent(t.Context(), 1, time.Millisecond); !errors.As(err, &read) || read.Kind != want {
			t.Errorf("%s: %+v (%v)", state, read, err)
		}
	}
}
