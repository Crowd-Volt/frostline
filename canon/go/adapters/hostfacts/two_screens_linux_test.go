package hostfacts

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
)

// presentOf is the record the display writes beside a picture of width x height points.
func presentOf(width, height uint32) []byte {
	record := make([]byte, 64)
	copy(record, "FLPR")
	binary.LittleEndian.PutUint32(record[4:], 1)
	for at := 8; at < 32; at += 8 { // sequence, count and time
		binary.LittleEndian.PutUint64(record[at:], 2)
	}
	binary.LittleEndian.PutUint32(record[48:], width)
	binary.LittleEndian.PutUint32(record[52:], height)
	return record
}

// twoScreenPhone is a session of a phone started on the inner of its two screens: its record, and where its pictures lie.
func twoScreenPhone(t *testing.T, app int) (state, frames string, record map[string]any) {
	t.Helper()
	f := exitFixture(t, app)
	frames = filepath.Join(f.state, "frames-a")
	return f.state, frames, map[string]any{"id": "s1", "state": "ready", "boot_id": "b", "t_up": 10.25, "supervisor_pid": 123,
		"runsh_pid": os.Getpid(), "frames": frames, "run": f.run,
		"device_type": map[string]any{"id": "iphone-duo", "points": []int{669, 951}, "screens": [][]int{{466, 678}, {669, 951}}}}
}

func storeOf(t *testing.T, record map[string]any) book {
	t.Helper()
	data, err := json.Marshal(record)
	if err != nil {
		t.Fatal(err)
	}
	return book{sessions: map[string][]byte{"named": data}}
}

// A phone with two screens is as large as the one that is lit, which the display says beside each picture; a size that is neither
// screen's is the device's own word against the record and is not taken. A phone with one screen is never asked.
func TestAPhoneThatFoldsHasTheSizeOfTheLitScreen(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // uid
	state, frames, record := twoScreenPhone(t, os.Getpid())
	read := func(record map[string]any) ControlSession {
		t.Helper()
		session, err := ReadControlSession(t.Context(), state, uid, "named", storeOf(t, record))
		if err != nil {
			t.Fatal(err)
		}
		return session
	}
	present := filepath.Join(frames, "display.present")
	size := func(s ControlSession) [2]int64 { return [2]int64{s.Geometry.Width, s.Geometry.Height} }
	started := read(record)
	if size(started) != [2]int64{669, 951} {
		t.Fatalf("before the first picture: %v", size(started))
	}
	for _, c := range []struct {
		picture []byte
		want    [2]int64
	}{
		{presentOf(466, 678), [2]int64{466, 678}}, {presentOf(669, 951), [2]int64{669, 951}},
		{presentOf(402, 874), [2]int64{669, 951}}, {presentOf(466, 951), [2]int64{669, 951}}, {presentOf(466, 678)[:52], [2]int64{669, 951}},
	} {
		if err := os.WriteFile(present, c.picture, 0o600); err != nil {
			t.Fatal(err)
		}
		if got := size(read(record)); got != c.want {
			t.Errorf("the display says %v: %v, want %v", c.picture[48:52], got, c.want)
		}
	}
	// The display holds the sequence odd while it copies a picture: the size stands all the same.
	copying := presentOf(466, 678)
	binary.LittleEndian.PutUint64(copying[8:], 3)
	if err := os.WriteFile(present, copying, 0o600); err != nil {
		t.Fatal(err)
	}
	folded := read(record)
	if size(folded) != [2]int64{466, 678} {
		t.Errorf("while a picture is copied: %v, the screen it was started with", size(folded))
	}
	if folded.SameScreen(&started) || folded.SameHost(&started) || !started.SameHost(&started) || !sameLaunch(&folded, &started) {
		t.Errorf("a fold is another launch, or the same screen: %+v", folded.Geometry)
	}
	one := map[string]any{}
	for key, value := range record {
		one[key] = value
	}
	one["device_type"] = map[string]any{"id": "iphone-17", "points": []int{402, 874}}
	if got := size(read(one)); got != [2]int64{402, 874} {
		t.Errorf("a phone with one screen took a size from the display: %v", got)
	}
}

// A read of the accessibility tree while the phone is folded is of neither screen for certain: it is stale, and the caller reads again.
func TestAReadAcrossAFoldIsStale(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // uid
	for name, during := range map[string][]byte{"nothing": presentOf(669, 951), "folded": presentOf(466, 678)} {
		t.Run(name, func(t *testing.T) {
			state, frames, record := twoScreenPhone(t, os.Getpid())
			present := filepath.Join(frames, "display.present")
			if err := os.WriteFile(present, presentOf(669, 951), 0o600); err != nil {
				t.Fatal(err)
			}
			store := storeOf(t, record)
			session, err := ReadControlSession(t.Context(), state, uid, "named", store)
			if err != nil {
				t.Fatal(err)
			}
			identity, client, err := ctrl.Client{Dial: treeServer(func() {
				if writeErr := os.WriteFile(present, during, 0o600); writeErr != nil {
					t.Error(writeErr)
				}
			})}.Identify(t.Context())
			if err != nil {
				t.Fatal(err)
			}
			read := &ObservationSession{state: state, uid: uid, device: model.DeviceID("named"), owners: store, session: session, control: client, identity: identity}
			if _, err = read.Tree(t.Context(), ctrl.Look{}); errors.Is(err, ctrl.ErrStale) != (name == "folded") {
				t.Errorf("%v", err)
			}
		})
	}
}

// The kit's own Duo profile: three postures, two screens, the numbers the runner writes for the start; no other profile has any.
func TestTheKitsPhoneThatFoldsSaysItsPostures(t *testing.T) {
	t.Parallel()
	profiles, err := filepath.Glob("../../../stack/devices/*.json")
	if err != nil || len(profiles) == 0 {
		t.Fatalf("%v %v", profiles, err)
	}
	for _, path := range profiles {
		raw, err := os.ReadFile(path) //nolint:gosec // the kit's own files
		if err != nil {
			t.Fatal(err)
		}
		row, ok := deviceTypeRow(raw)
		if !ok {
			t.Fatalf("%s is no device type", path)
		}
		var family string
		_ = json.Unmarshal(row.Family, &family)
		if family != "dual-panel" {
			if row.Postures != nil {
				t.Errorf("%s folds: %+v", path, row.Postures)
			}
			continue
		}
		if len(row.Postures) != 3 || row.Postures[0].Name != "closed" || row.Postures[0].Points == row.Postures[2].Points ||
			row.Postures[1].Points != row.Postures[2].Points || row.Postures[1].Regions == "" || row.Postures[1].Hinge != 2 {
			t.Errorf("%s: %+v", path, row.Postures)
		}
	}
}
