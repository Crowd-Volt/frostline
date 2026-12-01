package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"frostline/adapters/workspace/workspacetest"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// sealedKitShapedState is an installed device's host state: a session record and a control-socket folder that holds no
// <hash>.sock for the device, only the headless test endpoints.
func sealedKitShapedState(t *testing.T, session map[string]any) (state string) {
	t.Helper()
	// a short root: a unix socket path is at most 107 bytes and t.TempDir names it after the test
	state, err := os.MkdirTemp("", "fl")
	must(t, err)
	t.Cleanup(func() { _ = os.RemoveAll(state) })
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	agent := filepath.Join(state, "frostline-agent")
	must(t, os.MkdirAll(agent, 0o700))
	doc, marshalErr := json.Marshal(session)
	must(t, marshalErr)
	seedSolo(t, state, doc)
	sockets := filepath.Join(state, "control-socket")
	must(t, os.MkdirAll(sockets, 0o700))
	// headless test endpoints only, as on a real install
	must(t, os.WriteFile(filepath.Join(sockets, "test-0123456789abcdef01234567.sock"), nil, 0o600))
	return state
}

// A resident that answers as another session is a stale session.
func TestLookAndScreenshotRefuseAnotherSessionsResident(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
	pid := os.Getpid()
	state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
		"t_up": 5.0, "supervisor_pid": pid})
	key := fmt.Sprintf(`["s1","b",5,%d]`, pid)
	hash := sha256.Sum256([]byte(key))
	sockPath := filepath.Join(state, "control-socket", fmt.Sprintf("%x.sock", hash[:12]))
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", sockPath)
	if err != nil || listener == nil {
		t.Fatalf("listen: %v", err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	must(t, os.Chmod(sockPath, 0o600))
	go func() {
		for {
			conn, acceptErr := listener.Accept()
			if acceptErr != nil {
				return
			}
			go func() {
				defer func() { _ = conn.Close() }()
				var head [4]byte
				if _, readErr := io.ReadFull(conn, head[:]); readErr != nil {
					return
				}
				body := make([]byte, binary.BigEndian.Uint32(head[:]))
				if _, readErr := io.ReadFull(conn, body); readErr != nil {
					return
				}
				var req struct {
					ID int `json:"id"`
				}
				if json.Unmarshal(body, &req) != nil {
					return
				}
				// another session's identity: valid shape, wrong key
				reply, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": map[string]any{
					"session": `["other","b",5,1]`, "v": 2, "epoch": strings.Repeat("ab", 16), "generation": 1}})
				out := binary.BigEndian.AppendUint32(nil, uint32(len(reply))) //nolint:gosec // a short test reply
				_, _ = conn.Write(append(out, reply...))
			}()
		}
	}()
	bridge := &legacyBridge{procRoot: workspacetest.HostProc(t), owners: stateStore(t, state), r: &pyruntime.Runner{State: state, Wrapper: "/bin/false"}}
	for _, verb := range []string{"look", "screenshot"} {
		t.Run(verb, func(t *testing.T) {
			args, decodeErr := service.SchemaDecoder(catalog(), verb)(json.RawMessage(`{}`))
			must(t, decodeErr)
			call := &service.Request{
				Caller: service.Caller{Principal: principal.Principal{UID: uid, Role: principal.RoleService}},
				Verb:   wire.VerbName(verb),
				Args:   args,
				Reply:  wire.ReplyText,
				Output: wire.OutputJSON,
				Stdout: &bytes.Buffer{},
				Stderr: &bytes.Buffer{},
				Commit: func() error { return nil },
			}
			outcome, _ := observationHandlers(state, bridge, uid)[verb](t.Context(), call)
			if outcome.Err == nil || outcome.Err.Code != wire.CodeStaleSession {
				t.Fatalf("outcome %+v: another session's resident is a stale session", outcome)
			}
		})
	}
}

// A device whose socket is not served is told to relaunch, which publishes a new one: look and screenshot never guess
// from the device's files. Both shapes are covered: no socket at all (an older kit's launch) and the name a dead
// supervisor left behind, whose dial is refused.
func TestLookAndScreenshotWithoutAControlSocketSayRelaunch(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
	pid := os.Getpid()
	for _, shape := range []string{"absent", "dead"} {
		state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
			"t_up": 5.0, "supervisor_pid": pid})
		if shape == "dead" {
			hash := sha256.Sum256([]byte(fmt.Sprintf(`["s1","b",5,%d]`, pid)))
			sockPath := filepath.Join(state, "control-socket", fmt.Sprintf("%x.sock", hash[:12]))
			listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", sockPath)
			if err != nil || listener == nil {
				t.Fatalf("listen: %v", err)
			}
			unix, ok := listener.(*net.UnixListener)
			if !ok {
				t.Fatal("not a unix listener")
			}
			unix.SetUnlinkOnClose(false)
			must(t, os.Chmod(sockPath, 0o600))
			must(t, listener.Close())
			if info, statErr := os.Lstat(sockPath); statErr != nil || info.Mode()&os.ModeSocket == 0 {
				t.Fatalf("the dead socket is not left behind: %v", statErr)
			}
		}
		bridge := &legacyBridge{procRoot: workspacetest.HostProc(t), owners: stateStore(t, state), r: &pyruntime.Runner{State: state, Wrapper: "/bin/false"}}
		for _, verb := range []string{"look", "screenshot"} {
			t.Run(shape+" "+verb, func(t *testing.T) {
				args, decodeErr := service.SchemaDecoder(catalog(), verb)(json.RawMessage(`{}`))
				must(t, decodeErr)
				var stdout bytes.Buffer
				call := &service.Request{
					Caller: service.Caller{Principal: principal.Principal{UID: uid, Role: principal.RoleService}},
					Verb:   wire.VerbName(verb),
					Args:   args,
					Reply:  wire.ReplyText,
					Output: wire.OutputJSON,
					Stdout: &stdout,
					Stderr: &bytes.Buffer{},
					Commit: func() error { return nil },
				}
				outcome, _ := observationHandlers(state, bridge, uid)[verb](t.Context(), call)
				if outcome.Err == nil || outcome.Err.Code != wire.CodeEvidenceUnavailable || outcome.Code != 21 ||
					!strings.Contains(stdout.String(), `"next":"frostline relaunch`) || !strings.Contains(stdout.String(), "observer socket") {
					t.Fatalf("outcome %+v, stdout %q: a device with no resident is told to relaunch", outcome, stdout.String())
				}
			})
		}
	}
}
