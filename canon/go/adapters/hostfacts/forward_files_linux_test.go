package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/domain/status"
)

type oneSession struct{ doc string }

func (o oneSession) SessionDoc(context.Context, string) ([]byte, bool, error) {
	return []byte(o.doc), o.doc != "", nil
}

func exists(t *testing.T, path string) bool {
	t.Helper()
	_, err := os.Lstat(path)
	return err == nil
}

func TestForwardsListShowsLiveForwardsAndSweepsTheDeadAndOldOnes(t *testing.T) {
	self := os.Getpid()
	if processStart(self) == "" {
		t.Skip("no /proc")
	}
	state := t.TempDir()
	folder := ForwardFolder(state, "u1-d")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1_000_000, 0)
	alive := fmt.Sprintf(`"pid": %d, "pid_start": %q`, self, processStart(self))
	writeForward(t, folder, "web.json", `{"id": "web", "address": "127.100.1.2", "port": 8081, "reach": "localhost:8081", "name": "api.test", "session": "s1", `+alive+`, "extra": 1}`)
	writeForward(t, folder, "dead.json", `{"id": "dead", "reach": "localhost:9", "name": null, "pid": 1, "pid_start": "nope"}`)
	writeForward(t, folder, "mute.json", `{"id": "mute", "pid": 1, "pid_start": "nope"}`)
	writeForward(t, folder, "garbage.json", `not json`)
	writeForward(t, folder, "recent.ended.json", fmt.Sprintf(`{"id": "recent", "reach": "r:1", "name": "n", "why": "killed", "ended_at": %d, "session": "s2", "secret": "no"}`, now.Unix()-60))
	writeForward(t, folder, "old.ended.json", fmt.Sprintf(`{"id": "old", "ended_at": %d, "session": "s2"}`, now.Unix()-7200))
	writeForward(t, folder, "mine.ended.json", fmt.Sprintf(`{"id": "mine", "reach": "m:1", "ended_at": %d, "session": "s1"}`, now.Unix()-7200))
	writeForward(t, folder, "notes.txt", `x`)
	f := &Forwards{State: state, Now: func() time.Time { return now }, alive: func(*status.Session) bool { return true },
		Book: oneSession{doc: `{"id": "s1", "state": "running", "pid": 7}`}}

	got := f.List(t.Context(), "u1-d")
	if len(got.Live) != 1 {
		t.Fatalf("live %s", got.Live)
	}
	want := `{"id":"web","address":"127.100.1.2","port":8081,"name":"api.test","name_mapped":null,"name_why":null,"reach":"localhost:8081","session":"s1",` +
		`"since":null,"connections":null,"open":null,"refused":null,"limited":null,"bytes_to_device":null,"bytes_from_device":null,"pid":` +
		fmt.Sprint(self) + `,"localhost_mapped":null,"localhost_why":null,"target_health":null,"target_checked_at":null}`
	if string(got.Live[0]) != want {
		t.Errorf("row\n%s\nwant\n%s", got.Live[0], want)
	}
	var ended []string
	for _, row := range got.Ended {
		ended = append(ended, string(row))
	}
	wantEnded := []string{
		`{"id":"dead","reach":"localhost:9","name":null,"why":"the forward agent exited","ended_at":null,"session":null}`,
		`{"id":"mine","reach":"m:1","name":null,"why":null,"ended_at":` + fmt.Sprint(now.Unix()-7200) + `,"session":"s1"}`,
		`{"id":"recent","reach":"r:1","name":"n","why":"killed","ended_at":` + fmt.Sprint(now.Unix()-60) + `,"session":"s2"}`,
	}
	if strings.Join(ended, "\n") != strings.Join(wantEnded, "\n") {
		t.Errorf("ended\n%s\nwant\n%s", strings.Join(ended, "\n"), strings.Join(wantEnded, "\n"))
	}
	for _, name := range []string{"dead.json", "mute.json", "garbage.json", "old.ended.json"} {
		if exists(t, filepath.Join(folder, name)) {
			t.Errorf("%s was not swept", name)
		}
	}
	for _, name := range []string{"web.json", "recent.ended.json", "mine.ended.json", "notes.txt"} {
		if !exists(t, filepath.Join(folder, name)) {
			t.Errorf("%s was removed", name)
		}
	}
	if !json.Valid(got.Live[0]) {
		t.Error("a row is not JSON")
	}
}

func TestForwardsListWithNoSessionDropsOldNotesOfAnySession(t *testing.T) {
	state := t.TempDir()
	folder := ForwardFolder(state, "")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1_000_000, 0)
	writeForward(t, folder, "mine.ended.json", fmt.Sprintf(`{"id": "mine", "reach": "m:1", "ended_at": %d, "session": "s1"}`, now.Unix()-7200))
	f := &Forwards{State: state, Now: func() time.Time { return now }, Book: oneSession{}}
	if got := f.List(t.Context(), ""); len(got.Ended) != 0 || exists(t, filepath.Join(folder, "mine.ended.json")) {
		t.Errorf("an old note with no session up stays: %s", got.Ended)
	}
	if got := f.List(t.Context(), "nowhere"); len(got.Live) != 0 || len(got.Ended) != 0 {
		t.Errorf("a device with no folder: %+v", got)
	}
}

// The account's range comes from the namespace service's record: its `net` is the second octet minus 100, absent or unreadable is 0.
func TestForwardsAddressIsInTheAccountsOwnRange(t *testing.T) {
	record := filepath.Join(t.TempDir(), "userns.json")
	old := namespaceRecord
	namespaceRecord = record
	t.Cleanup(func() { namespaceRecord = old })
	f := &Forwards{State: "/var/lib/frostline"}
	if got := f.Address("lap1"); !strings.HasPrefix(got, "127.100.") {
		t.Errorf("no record: %s", got)
	}
	if err := os.WriteFile(record, []byte(`{"uid":1,"net":7}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := f.Address("lap1"); !strings.HasPrefix(got, "127.107.") {
		t.Errorf("net 7: %s", got)
	}
	if err := os.WriteFile(record, []byte(`{"net":99}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := f.Address("lap1"); !strings.HasPrefix(got, "127.100.") {
		t.Errorf("net out of range: %s", got)
	}
}

// Address is the same for every session of a device, in the guard's range, and differs between devices.
func TestForwardsAddressIsStablePerDeviceInTheGuardedRange(t *testing.T) {
	f := &Forwards{State: "/var/lib/frostline"}
	a, b := f.Address("u1-d"), f.Address("u2-d")
	if a == b || a != f.Address("u1-d") {
		t.Errorf("addresses %s %s", a, b)
	}
	var o1, o2, o3 int
	if n, err := fmt.Sscanf(a, "127.%d.%d.%d", &o1, &o2, &o3); n != 3 || err != nil || o1 < 100 || o1 > 199 || o3 < 1 || o3 > 254 {
		t.Errorf("address %s", a)
	}
}
