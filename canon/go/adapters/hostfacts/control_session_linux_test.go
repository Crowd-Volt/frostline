package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
)

func TestReadControlSessionInstalledLayout(t *testing.T) {
	state := t.TempDir()
	const device model.DeviceID = "named"
	dir := filepath.Join(state, "frostline-agent", "devices", string(device))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "session.json")
	record := []byte(`{"id":"named","state":"ready","boot_id":"test-boot","t_up":10.25,"supervisor_pid":123}`)
	if err := os.WriteFile(path, record, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o664); err != nil { //nolint:gosec // exercise installed permissions
		t.Fatal(err)
	}
	uid := uint32(os.Geteuid()) //nolint:gosec // Linux effective uid is a uint32
	session, err := ReadControlSession(t.Context(), state, uid, device, book{})
	if err != nil {
		t.Fatal(err)
	}
	if session.Endpoint.Root != state || session.Endpoint.PID != 123 {
		t.Fatalf("unexpected control endpoint: %+v", session.Endpoint)
	}
	if err := os.Chmod(path, 0o666); err != nil { //nolint:gosec // exercise rejection of unsafe permissions
		t.Fatal(err)
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, book{}); !errors.Is(err, ErrControlPeer) {
		t.Fatalf("world-writable session returned %v, want ErrControlPeer", err)
	}
}

// The session's owner is its run's owner in the store; an "owner" in session.json (device-readable state) is ignored.
func TestControlSessionOwnerComesFromTheStore(t *testing.T) {
	state := t.TempDir()
	const device model.DeviceID = "named"
	dir := filepath.Join(state, "frostline-agent", "devices", string(device))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	run := filepath.Join(state, "runs", "r1")
	record := []byte(`{"id":"r1","state":"ready","boot_id":"b","t_up":10.25,"supervisor_pid":123,"owner":"mallory","run":"` + run + `"}`)
	if err := os.WriteFile(filepath.Join(dir, "session.json"), record, 0o600); err != nil {
		t.Fatal(err)
	}
	uid := uint32(os.Geteuid()) //nolint:gosec // Linux effective uid is a uint32
	for _, c := range []struct {
		owners book
		want   model.Owner
	}{{book{owners: map[string]string{"run:r1": "alice"}}, "alice"}, {book{}, ""}} {
		session, err := ReadControlSession(t.Context(), state, uid, device, c.owners)
		if err != nil || session.Owner != c.want {
			t.Fatalf("owner %q (%v), want %q", session.Owner, err, c.want)
		}
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, book{fail: map[string]bool{"run:r1": true}}); !errors.Is(err, errBook) {
		t.Fatalf("store error: %v", err)
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device, nil); !errors.Is(err, ErrNoOwnerBook) {
		t.Fatalf("no store: %v", err)
	}
}
