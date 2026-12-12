package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
	inputverbs "frostline/service/verbs/input"
)

// soloReady is a state root and store holding a ready solo session with no resident behind it: a call that finds the record
// gets past the session read and stops at the missing control socket.
func soloReady(t *testing.T) (string, *sqlite.Store, uint32) {
	t.Helper()
	state := t.TempDir()
	if err := os.MkdirAll(filepath.Join(state, "frostline-agent"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // owner-only state root for the pinned-directory check
		t.Fatal(err)
	}
	store := testOwners(t)
	seedSession(t, store, sqlite.SoloSession, []byte(fmt.Sprintf(`{"id":"s1","boot_id":"b","state":"ready","t_up":5.0,"supervisor_pid":%d,"supervisor_ino":%d}`, os.Getpid(), selfIno(t))))
	return state, store, uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
}

// root ruling 12-10: "solo" names the session started without --device on every control path that reads the session store
// through hostfacts.sessionRecord, as status reads it. Each path is called with the device as its handler gets it: "solo"
// must reach the same place as "" (past the session read), and a name with no session must still be no session.
func TestSoloReachesTheUnnamedSessionOnEveryControlPath(t *testing.T) {
	t.Parallel()
	state, store, uid := soloReady(t)
	t.Run("look", func(t *testing.T) {
		handlers := observationHandlers(state, &legacyBridge{owners: store, r: &pyruntime.Runner{State: state}}, uid)
		look := func(device string) *wire.Error {
			args, err := service.SchemaDecoder(catalog(), "look")(json.RawMessage(`{}`))
			if err != nil {
				t.Fatal(err)
			}
			call := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: uid}}, Verb: "look", Args: args,
				Device: wire.DeviceID(device), Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &bytes.Buffer{},
				Stderr: &bytes.Buffer{}, Commit: func() error { return nil }}
			served, _ := handlers["look"](t.Context(), call)
			return renderObservationFailure(call, served).Err
		}
		for _, device := range []string{"", "solo"} {
			if got := look(device); got == nil || got.Code != wire.CodeEvidenceUnavailable {
				t.Fatalf("look on %q: %+v, want the missing observer socket of the solo session", device, got)
			}
		}
		if got := look("nobody"); got == nil || got.Code != wire.CodeNoSession {
			t.Fatalf("look on a device with no session: %+v", got)
		}
	})
	t.Run("tap", func(t *testing.T) {
		tap := func(device string) error {
			_, err := (&nativeTap{store: store, state: state, uid: uid, owner: "me"}).open(t.Context(),
				&service.Request{Device: wire.DeviceID(device)}, func(ports.Hold, bool) error { return nil })
			return err
		}
		var none *inputverbs.TapNoSession
		unnamed, solo := tap(""), tap("solo")
		if errors.As(solo, &none) || solo == nil || unnamed == nil || solo.Error() != unnamed.Error() {
			t.Fatalf("tap on \"solo\": %v; on \"\": %v", solo, unnamed)
		}
		if err := tap("nobody"); !errors.As(err, &none) {
			t.Fatalf("tap on a device with no session: %v", err)
		}
	})
	t.Run("type", func(t *testing.T) {
		open := hostfacts.OpenTypist(state, uid, store)
		for _, device := range []model.DeviceID{"", "solo"} {
			if _, err := open(t.Context(), device); !errors.Is(err, hostfacts.ErrNoControlSocket) {
				t.Fatalf("type on %q: %v, want the missing control socket of the solo session", device, err)
			}
		}
		if _, err := open(t.Context(), "nobody"); !errors.Is(err, hostfacts.ErrNoControlSession) {
			t.Fatalf("type on a device with no session: %v", err)
		}
	})
}
