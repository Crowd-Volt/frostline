package hostfacts

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
)

// treeServer is a phone's control server that answers a ping and a read of the tree. It calls during after it was asked for the tree
// and before it answers: whatever during does happens while the read is under way, every time.
func treeServer(during func()) ctrl.Dial {
	return func(context.Context) (net.Conn, error) {
		local, remote := net.Pipe()
		go func() {
			defer func() { _ = remote.Close() }()
			for {
				var size [4]byte
				if _, err := io.ReadFull(remote, size[:]); err != nil {
					return
				}
				body := make([]byte, binary.BigEndian.Uint32(size[:]))
				var request struct {
					Method string          `json:"method"`
					ID     json.RawMessage `json:"id"`
				}
				if _, err := io.ReadFull(remote, body); err != nil || json.Unmarshal(body, &request) != nil {
					return
				}
				result := `{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":2,"plan":1,"facts":1,"looks":1}`
				if request.Method == "tree" {
					during()
					result = `{"status":"ok","nodes":[]}`
				}
				reply := []byte(`{"jsonrpc":"2.0","id":` + string(request.ID) + `,"result":` + result + `}`)
				binary.BigEndian.PutUint32(size[:], uint32(len(reply))) //nolint:gosec // a short reply
				if _, err := remote.Write(append(size[:], reply...)); err != nil {
					return
				}
			}
		}()
		return local, nil
	}
}

// The supervisor writes how an app ended when it has found out, and that can be after `relaunch` has put the next app in its place and
// said ready. A read of the next app's screen that is under way then is still a read of the same session.
func TestAReadGoesOnWhenTheLastAppsExitIsWritten(t *testing.T) {
	ended := exitedApp(t)
	running := os.Getpid()
	for name, tc := range map[string]struct {
		change map[string]any // what is written into the session's record while the tree is read
		moves  func(frames string) error
		app    int // the app on the screen
		stale  bool
	}{
		"nothing": {app: running},
		"the exit of the app before it": {app: running,
			change: map[string]any{"app_exit": map[string]any{"pid": ended, "exit_signal": "SIGKILL", "verified": true}}},
		"the exit of the app on the screen": {app: ended, stale: true,
			change: map[string]any{"app_exit": map[string]any{"pid": ended, "exit_signal": "SIGKILL", "verified": true}}},
		"an exit, and nobody is named on the screen": {app: running, stale: true,
			change: map[string]any{"app_exit": map[string]any{"pid": ended, "verified": true}},
			moves:  func(frames string) error { return os.Truncate(filepath.Join(frames, "client-pid.txt"), 0) }},
		"an exit, and the pictures' folder was moved just now": {app: running, stale: true,
			change: map[string]any{"app_exit": map[string]any{"pid": ended, "verified": true}},
			moves:  func(frames string) error { return os.Rename(frames, frames+".g1") }},
		"another launch's folder":  {app: running, stale: true, change: map[string]any{"frames": "/elsewhere"}},
		"another launch's process": {app: running, stale: true, change: map[string]any{"supervisor_pid": 124}},
		"another folder, and the exit of the app before it": {app: running, stale: true,
			change: map[string]any{"frames": "/elsewhere", "app_exit": map[string]any{"pid": ended, "verified": true}}},
	} {
		t.Run(name, func(t *testing.T) {
			f := exitFixture(t, tc.app)
			record := map[string]any{"id": "s1", "state": "ready", "boot_id": "b", "t_up": 10.25, "supervisor_pid": 123, "generation": 2,
				"runsh_pid": os.Getpid(), "frames": filepath.Join(f.state, "frames-a"), "run": f.run}
			write := func() []byte {
				data, err := json.Marshal(record)
				if err != nil {
					t.Error(err)
				}
				return data
			}
			store := book{sessions: map[string][]byte{"named": write()}}
			uid := uint32(os.Getuid()) //nolint:gosec // uid
			session, err := ReadControlSession(t.Context(), f.state, uid, "named", store)
			if err != nil {
				t.Fatal(err)
			}
			identity, client, err := ctrl.Client{Dial: treeServer(func() {
				for key, value := range tc.change {
					record[key] = value
				}
				store.sessions["named"] = write()
				if tc.moves != nil {
					if moveErr := tc.moves(filepath.Join(f.state, "frames-a")); moveErr != nil {
						t.Error(moveErr)
					}
				}
			})}.Identify(t.Context())
			if err != nil {
				t.Fatal(err)
			}
			s := &ObservationSession{state: f.state, uid: uid, device: model.DeviceID("named"), owners: store, session: session,
				identity: identity, control: client}
			if _, err = s.Tree(t.Context(), ctrl.Look{}); errors.Is(err, ctrl.ErrStale) != tc.stale || err != nil && !tc.stale {
				t.Errorf("the read under way: %v", err)
			}
			if err = s.Check(t.Context()); errors.Is(err, ctrl.ErrStale) != tc.stale || err != nil && !tc.stale {
				t.Errorf("the check after it (app %s): %v", strconv.Itoa(tc.app), err)
			}
		})
	}
}
