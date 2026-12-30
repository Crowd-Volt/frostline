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

// A call that names no device, while devices with names are up, hears their names: "nothing has been started on this box" was not true.
func TestATapWithoutANameNamesTheDevicesThatAreUp(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // owner-only state root for the pinned-directory check
		t.Fatal(err)
	}
	store, uid := testOwners(t), uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
	live := fmt.Sprintf(`"state":"ready","boot_id":%q,"supervisor_pid":%d,"supervisor_ino":%d`, service.HostBootID(), os.Getpid(), selfIno(t))
	tap := func() (string, map[string]string) {
		_, err := (&nativeTap{store: store, state: state, uid: uid, owner: "me"}).open(t.Context(), &service.Request{}, func(ports.Hold, bool) error { return nil })
		var none *inputverbs.TapNoSession
		if !errors.As(err, &none) {
			t.Fatalf("tap without a session: %v", err)
		}
		fields := map[string]string{}
		for _, f := range none.Fields {
			fields[f.Key] = string(f.Value)
		}
		return none.Error(), fields
	}
	for _, step := range []struct{ device, record, says, next string }{
		{"bgcache", `{"id":"b1","device":"bgcache",` + live + `}`, "no app is running: nothing has been started on this box", `"frostline app list"`},
		{"d9", `{"id":"p1","device":"d9","standby":{"pool":true},` + live + `}`, "no app is running: nothing has been started on this box", `"frostline app list"`},
		{"gone", `{"id":"g1","device":"gone","state":"ended"}`, "no app is running: nothing has been started on this box", `"frostline app list"`},
		{"flb", `{"id":"s1","device":"flb",` + live + `}`, "no app is running without a device name: flb is up", `"frostline --device flb look"`},
		{"d1", `{"id":"s2","device":"d1",` + live + `}`, "no app is running without a device name: d1, flb are up", `"frostline device list"`},
		{"@solo", `{"id":"s3","state":"ended","reason":"down","app":{"source":"/a/Demo.app"}}`,
			"no app is running without a device name: d1, flb are up. Without a name, Demo was stopped (down)", `"frostline device list"`},
	} {
		seedSession(t, store, step.device, []byte(step.record))
		if said, fields := tap(); said != step.says || fields["next"] != step.next {
			t.Errorf("with %s: %q, next %s", step.device, said, fields["next"])
		}
	}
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
		// why there is none is in the device's record: a tap after a `down` does not say that nothing was ever started there
		live := fmt.Sprintf(`"boot_id":%q,"supervisor_pid":%d,"supervisor_ino":%d`, service.HostBootID(), os.Getpid(), selfIno(t))
		for device, want := range map[string][2]string{
			"nobody": {"null", "no app is running: nothing has been started on device nobody"},
			"downed": {`{"id":"s2","state":"ended","reason":"down","app":{"display":"Hello"}}`, "no app is running: Hello was stopped (down)"},
			"left":   {`{"id":"s3","state":"relaunching","relaunch_abandoned":{"t0":5.0},` + live + `}`, "the device relaunch was abandoned; nothing is finishing it"},
			"moving": {`{"id":"s4","state":"relaunching",` + live + `}`, "the device is relaunching"},
		} {
			if want[0] != "null" {
				seedSession(t, store, device, []byte(want[0]))
			}
			if err := tap(device); !errors.As(err, &none) || none.Error() != want[1] || len(none.Fields) == 0 {
				t.Errorf("tap on %s: %v", device, err)
			}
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
