package hostfacts

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/domain/model"
)

// The kill is read from the session store's record (its out-of-memory reason and end time) and the size from the unit's memory
// record in the session's own controller folder; a live session, another end, or no record is no kill. A memory record that is
// a link, or a unit name that is not a launch unit's, gives no size: the kill is still reported.
func TestAMemoryKillIsReadFromTheRecordAndItsControllersMemoryRecord(t *testing.T) {
	state := t.TempDir()
	unit := launchUnitPrefix + "20261214T000102Z-abcdef"
	ctl := filepath.Join(state, "controller-runs", "app-h85-I-20261214T000102Z-abcdef")
	writeFile(t, filepath.Join(ctl, "unit-cgroup.json"), `{"cgroup":{"unit":"`+unit+`.service","files":{"memory.events":"low 0\nhigh 0\nmax 12\noom 1\noom_kill 1\n",`+
		`"memory.peak":"3900000000\n","memory.max":"4000000000\n"}}}`)
	linked := launchUnitPrefix + "20261214T000102Z-0bad00"
	other := filepath.Join(state, "elsewhere.json")
	writeFile(t, other, `{"cgroup":{"files":{"memory.events":"oom_kill 9\n","memory.peak":"1\n","memory.max":"2\n"}}}`)
	if err := os.MkdirAll(filepath.Join(state, "controller-runs", "app-h85-I-20261214T000102Z-0bad00"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(state, "controller-runs", "app-h85-I-20261214T000102Z-0bad00", "unit-cgroup.json")); err != nil {
		t.Fatal(err)
	}
	oom := `"reason":"out of memory: the kernel ended the whole device at a memory ceiling (frostline limits shows yours)"`
	b := book{sessions: map[string][]byte{
		"d1":     []byte(`{"id":"s-1","state":"ended",` + oom + `,"ended":1797206462.5,"unit":"` + unit + `","app":{"app_name":"Big Feed.app"},"variant":"device+runtime.other"}`),
		"d2":     []byte(`{"id":"s-2","state":"ended","reason":"down","ended":1797206462,"unit":"` + unit + `"}`),
		"d3":     []byte(`{"id":"s-3","state":"ready",` + oom + `,"unit":"` + unit + `"}`),
		"d4":     []byte(`{"id":"s-4","state":"failed",` + oom + `,"unit":"` + linked + `","variant":7}`), // a variant of another shape is none
		"d5":     []byte(`{"id":"s-5","state":"ended",` + oom + `,"unit":"../../elsewhere"}`),
		"@solo":  []byte(`{"id":"s-6","state":"ended",` + oom + `}`),
		"broken": []byte(`{"state":`),
	}, fail: map[string]bool{"session:down": true}}
	k := MemoryKills{Book: b, State: state, UID: uint32(os.Getuid())} //nolint:gosec // a test's own uid

	got, killed, err := k.Killed(t.Context(), "d1")
	if err != nil || !killed {
		t.Fatalf("d1: %+v %v %v", got, killed, err)
	}
	if got.Session != "s-1" || got.App != "Big Feed" || got.Peak != 3_900_000_000 || got.Limit != 4_000_000_000 || got.Kills != 1 || got.Variant != "device+runtime.other" ||
		!got.Ended.Equal(time.Unix(1797206462, 500_000_000)) {
		t.Fatalf("d1: %+v", got)
	}
	for _, d := range []string{"d2", "d3", "nothing"} {
		if got, killed, err := k.Killed(t.Context(), model.DeviceID(d)); killed || err != nil {
			t.Errorf("%s: %+v %v", d, got, err)
		}
	}
	for _, d := range []string{"d4", "d5", ""} {
		got, killed, err := k.Killed(t.Context(), model.DeviceID(d))
		if err != nil || !killed || got.Peak != 0 || got.Limit != 0 || got.Kills != 0 {
			t.Errorf("%q: a kill with no size: %+v %v", d, got, err)
		}
	}
	for _, d := range []string{"down", "broken"} {
		if _, killed, err := k.Killed(t.Context(), model.DeviceID(d)); err == nil || killed {
			t.Errorf("%s: a store that does not answer, or a record it cannot decode, is an error, not no kill", d)
		}
	}
}
