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
	session, err := ReadControlSession(t.Context(), state, uid, device)
	if err != nil {
		t.Fatal(err)
	}
	if session.Endpoint.Root != state || session.Endpoint.PID != 123 {
		t.Fatalf("unexpected control endpoint: %+v", session.Endpoint)
	}
	if err := os.Chmod(path, 0o666); err != nil { //nolint:gosec // exercise rejection of unsafe permissions
		t.Fatal(err)
	}
	if _, err := ReadControlSession(t.Context(), state, uid, device); !errors.Is(err, ErrControlPeer) {
		t.Fatalf("world-writable session returned %v, want ErrControlPeer", err)
	}
}
