package hostfacts

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestStatusSessionBindsInstalledRunOwner(t *testing.T) {
	h := Host{State: filepath.Join(t.TempDir(), "var", "lib", "frostline")}
	device := filepath.Join(h.State, "frostline-agent", "devices", "canary-core")
	const id = "agent-test-canary-core"
	run := filepath.Join(h.State, "runs", id)
	for _, dir := range []string{device, run} {
		if ferr := os.MkdirAll(dir, 0o700); ferr != nil {
			t.Fatal(ferr)
		}
	}
	write := func(name string, value any) {
		t.Helper()
		body, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		if ferr := os.WriteFile(name, body, 0o600); ferr != nil {
			t.Fatal(ferr)
		}
	}
	sessionFile := filepath.Join(device, "session.json")
	ownerFile := filepath.Join(run, "owner.json")
	session := map[string]any{"id": id, "run": run, "device": "canary-core", "state": "ready", "owner": "bob", "supervisor_pid": 5}
	write(sessionFile, session)
	write(ownerFile, map[string]string{"owner": "alice"})
	for _, file := range []string{sessionFile, ownerFile} {
		if ferr := os.Chmod(file, 0o664); ferr != nil { //nolint:gosec // installed service-private group mode
			t.Fatal(ferr)
		}
	}
	uid, gid := uint32(os.Geteuid()), uint32(os.Getegid()) //nolint:gosec // IDs returned by the kernel
	read := func() (StatusSession, error) {
		return h.ReadStatusSession(t.Context(), "canary-core", "alice", uid, gid)
	}
	got, err := read()
	if err != nil || got.Owner != "alice" || got.ID != id {
		t.Fatalf("read returned %+v, %v", got, err)
	}

	if denied, rerr := h.ReadStatusSession(t.Context(), "canary-core", "bob", uid, gid); !errors.Is(rerr, ErrStatusOwner) || !reflect.DeepEqual(denied, StatusSession{}) {
		t.Fatalf("different member received %+v, %v", denied, rerr)
	}
	if ferr := os.Remove(ownerFile); ferr != nil {
		t.Fatal(ferr)
	}
	if denied, rerr := read(); !errors.Is(rerr, ErrStatusOwner) || !reflect.DeepEqual(denied, StatusSession{}) {
		t.Fatalf("missing owner returned %+v, %v", denied, rerr)
	}
	write(ownerFile, map[string]string{"owner": "alice"})

	session["run"] = filepath.Join(h.State, "runs", "different-run")
	write(sessionFile, session)
	if got, err = read(); !errors.Is(err, errStatusSession) {
		t.Fatalf("accepted mismatched run: %+v, %v", got, err)
	}
	session["run"] = run
	session["device"] = "different-device"
	write(sessionFile, session)
	if got, err = read(); !errors.Is(err, errStatusSession) {
		t.Fatalf("accepted mismatched device: %+v, %v", got, err)
	}
	if _, err := h.ReadStatusSession(t.Context(), "unclaimed", "alice", uid, gid); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("unclaimed device returned %v", err)
	}
}

func TestStatusSessionRejectsUntrustedRecord(t *testing.T) {
	for _, tc := range []string{"symlink", "writable", "oversized", "duplicate", "wrong UID", "wrong GID"} {
		t.Run(tc, func(t *testing.T) {
			h := Host{State: t.TempDir()}
			dir := filepath.Join(h.State, "frostline-agent", "devices", "canary-core")
			if ferr := os.MkdirAll(dir, 0o700); ferr != nil {
				t.Fatal(ferr)
			}
			name := filepath.Join(dir, "session.json")
			valid, err := json.Marshal(StatusSession{ID: "run", Device: "canary-core", Run: filepath.Join(h.State, "runs", "run"), State: "ready"})
			if err != nil {
				t.Fatal(err)
			}
			file := name
			uid, gid := uint32(os.Geteuid()), uint32(os.Getegid()) //nolint:gosec // IDs returned by the kernel
			switch tc {
			case "symlink":
				file = filepath.Join(h.State, "outside")
			case "oversized":
				valid = append(valid, strings.Repeat(" ", statusSessionLimit)...)
			case "duplicate":
				valid = append(valid[:len(valid)-1], []byte(`,"id":"run"}`)...)
			case "wrong UID":
				uid++
			}
			if ferr := os.WriteFile(file, valid, 0o600); ferr != nil {
				t.Fatal(ferr)
			}
			switch tc {
			case "symlink":
				if ferr := os.Symlink(file, name); ferr != nil {
					t.Fatal(ferr)
				}
			case "writable":
				if ferr := os.Chmod(file, 0o666); ferr != nil { //nolint:gosec // untrusted test fixture
					t.Fatal(ferr)
				}
			case "wrong GID":
				gid++
				if ferr := os.Chmod(file, 0o664); ferr != nil { //nolint:gosec // untrusted test fixture
					t.Fatal(ferr)
				}
			}
			got, err := h.ReadStatusSession(t.Context(), "canary-core", "alice", uid, gid)
			if err == nil || errors.Is(err, os.ErrNotExist) {
				t.Fatalf("untrusted session returned %+v, %v", got, err)
			}
		})
	}
}
