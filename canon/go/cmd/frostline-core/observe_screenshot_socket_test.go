package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/legacy"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/service"
)

// Canary 5n: screenshot had no route for a device without a resident control socket and failed as evidence-unavailable, exactly
// as look did before #1636. The socket is published by default now (FROSTLINE_CTRL_SOCKET=0 opts out), but a device launched by an
// older kit, with the opt-out, or by a supervisor that did not park has none, so both routes must work on a sealed-kit-shaped
// state: a ready session and a control-socket folder that holds no <hash>.sock for the device.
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
	must(t, os.WriteFile(filepath.Join(agent, "session.json"), doc, 0o600))
	sockets := filepath.Join(state, "control-socket")
	must(t, os.MkdirAll(sockets, 0o700))
	// headless test endpoints only, as on a real install
	must(t, os.WriteFile(filepath.Join(sockets, "test-0123456789abcdef01234567.sock"), nil, 0o600))
	return state
}

func screenshotCall(t *testing.T, uid uint32, argsJSON string, stdout, stderr io.Writer,
	artifact func(wire.Artifact, *os.File) error) *service.Call {
	t.Helper()
	args, err := service.SchemaDecoder(catalog(), "screenshot")(json.RawMessage(argsJSON))
	must(t, err)
	return &service.Call{Verb: "screenshot", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: stdout, Stderr: stderr,
		Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}, Artifact: artifact}
}

func TestScreenshotWithoutAControlSocketIsServedByTheLegacyRoute(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
	t.Run("caller path is published as an artifact", func(t *testing.T) {
		state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
			"t_up": 5.0, "supervisor_pid": 7})
		requested := filepath.Join(t.TempDir(), "member.png")
		wrapper := filepath.Join(state, "wrapper")
		must(t, os.WriteFile(wrapper, []byte("#!/bin/sh\nset -eu\nprintf png > \"$FROSTLINE_CORE_IO_DIR/path.png\"\n"), 0o700)) //nolint:gosec // private test wrapper
		bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
		var got []byte
		var sent wire.Artifact
		var stdout, stderr bytes.Buffer
		call := screenshotCall(t, uid, `{"path":"`+requested+`"}`, &stdout, &stderr, func(a wire.Artifact, f *os.File) error {
			sent = a
			var readErr error
			got, readErr = io.ReadAll(f)
			return readErr
		})
		outcome := observationHandlers(state, bridge, uid)["screenshot"](t.Context(), call)
		if outcome.Err != nil || outcome.Code != 0 || string(got) != "png" || sent.Name != "path" || sent.Kind != wire.ArtifactFile ||
			strings.Contains(stdout.String()+stderr.String(), "evidence-unavailable") {
			t.Fatalf("outcome %+v, artifact %+v, bytes %q, stdout %q, stderr %q", outcome, sent, got, stdout.String(), stderr.String())
		}
		if _, statErr := os.Lstat(requested); !os.IsNotExist(statErr) {
			t.Fatalf("the service wrote the caller's path: %v", statErr)
		}
		entries, readErr := os.ReadDir(filepath.Join(state, "core-io"))
		if readErr == nil && len(entries) != 0 {
			t.Fatalf("private directory retained: %v", entries)
		}
	})
	t.Run("no path is the service's own run folder", func(t *testing.T) {
		state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
			"t_up": 5.0, "supervisor_pid": 7})
		seen := filepath.Join(state, "wrapper-args")
		wrapper := filepath.Join(state, "wrapper")
		must(t, os.WriteFile(wrapper, []byte("#!/bin/sh\necho \"$@\" > "+seen+"\necho '{\"ok\": true, \"path\": \"/run/shots/1.png\"}'\n"), 0o700)) //nolint:gosec // private test wrapper
		bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
		var stdout, stderr bytes.Buffer
		delivered := false
		call := screenshotCall(t, uid, `{}`, &stdout, &stderr, func(wire.Artifact, *os.File) error { delivered = true; return nil })
		outcome := observationHandlers(state, bridge, uid)["screenshot"](t.Context(), call)
		args, readErr := os.ReadFile(seen) //nolint:gosec // private test file
		if outcome.Err != nil || outcome.Code != 0 || delivered || !strings.Contains(stdout.String(), "/run/shots/1.png") ||
			readErr != nil || !strings.Contains(string(args), "screenshot") {
			t.Fatalf("outcome %+v, delivered %v, stdout %q, args %q (%v)", outcome, delivered, stdout.String(), args, readErr)
		}
	})
	t.Run("a failed Python screenshot delivers nothing", func(t *testing.T) {
		state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
			"t_up": 5.0, "supervisor_pid": 7})
		wrapper := filepath.Join(state, "wrapper")
		must(t, os.WriteFile(wrapper, []byte("#!/bin/sh\nprintf partial > \"$FROSTLINE_CORE_IO_DIR/path.png\"\nexit 3\n"), 0o700)) //nolint:gosec // private test wrapper
		bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
		delivered := false
		call := screenshotCall(t, uid, `{"path":"/sample.png"}`, io.Discard, io.Discard,
			func(wire.Artifact, *os.File) error { delivered = true; return nil })
		outcome := observationHandlers(state, bridge, uid)["screenshot"](t.Context(), call)
		if outcome.Code != 3 || delivered {
			t.Fatalf("a failed screenshot delivered %v, outcome %+v", delivered, outcome)
		}
	})
}

// The real legacy adapter and the real Python CLI on the same no-socket state shape (the lesson of #1648: a stub wrapper never
// met the CLI's own refusals). DisplayHost's frame is a planted display.rgba and FROSTLINE_DEMAND=0 (a runtime without the demand
// page), so the CLI reads the frame as it does on a device.
func TestScreenshotWithoutAControlSocketRunsTheRealPythonCLI(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	must(t, err)
	home := filepath.Dir(tools)
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	must(t, err)
	frames := filepath.Join(t.TempDir(), "frames")
	must(t, os.MkdirAll(frames, 0o700))
	run := filepath.Join(t.TempDir(), "run")
	must(t, os.MkdirAll(run, 0o700))
	state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": strings.TrimSpace(string(boot)), "state": "ready", "frames": frames,
		"run": run, "app_run": run, "t_up": float64(time.Now().Unix()), "supervisor_pid": os.Getpid(), "supervisor_t": float64(time.Now().Unix())})
	// 402x874 RGBA: the CLI's default display size
	must(t, os.WriteFile(filepath.Join(frames, "display.rgba"), bytes.Repeat([]byte{0x20, 0x40, 0x80, 0xff}, 402*874), 0o600))
	wrapper := filepath.Join(state, "wrapper")
	script := "#!/bin/sh\nFROSTLINE_DEMAND=0 exec " + python + " -B " + filepath.Join(tools, "frostline.py") + " \"$@\"\n"
	must(t, os.WriteFile(wrapper, []byte(script), 0o700)) //nolint:gosec // private test wrapper
	uid := uint32(os.Getuid())                            //nolint:gosec // a process uid is not negative
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Home: home, Wrapper: wrapper,
		SvcName: "frostline", SvcHome: state, RuntimeDir: state}}
	var stdout, stderr bytes.Buffer
	call := screenshotCall(t, uid, `{}`, &stdout, &stderr, nil)
	outcome := observationHandlers(state, bridge, uid)["screenshot"](t.Context(), call)
	var reply struct {
		Path string `json:"path"`
		OK   bool   `json:"ok"`
		W    int    `json:"w"`
		H    int    `json:"h"`
	}
	if outcome.Err != nil || outcome.Code != 0 || json.Unmarshal(stdout.Bytes(), &reply) != nil || !reply.OK || reply.W != 402 || reply.H != 874 {
		t.Fatalf("outcome %+v, stdout %q, stderr %q: the legacy screenshot must return a screenshot result", outcome, stdout.String(), stderr.String())
	}
	png, readErr := os.ReadFile(reply.Path) //nolint:gosec // the CLI's own run folder under the test's temp directory
	if readErr != nil || !bytes.HasPrefix(png, []byte("\x89PNG\r\n\x1a\n")) {
		t.Fatalf("the screenshot at %q is not a PNG (%v)", reply.Path, readErr)
	}
}

// With the socket present the native route owns the call: a resident that answers as another session is a stale session, never a
// silent fall back to Python (which would hide a real fault behind a slower route).
func TestLookAndScreenshotWithAControlSocketNeverTakeTheLegacyRoute(t *testing.T) {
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
	seen := filepath.Join(state, "wrapper-ran")
	wrapper := filepath.Join(state, "wrapper")
	must(t, os.WriteFile(wrapper, []byte("#!/bin/sh\ntouch "+seen+"\n"), 0o700)) //nolint:gosec // private test wrapper
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
	for _, verb := range []string{"look", "screenshot"} {
		t.Run(verb, func(t *testing.T) {
			args, decodeErr := service.SchemaDecoder(catalog(), verb)(json.RawMessage(`{}`))
			must(t, decodeErr)
			call := &service.Call{Verb: wire.VerbName(verb), Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{},
				Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}}
			outcome := observationHandlers(state, bridge, uid)[verb](t.Context(), call)
			if outcome.Err == nil || outcome.Err.Code != wire.CodeStaleSession {
				t.Fatalf("outcome %+v: a socket that is there must be served natively (stale session here)", outcome)
			}
			if _, statErr := os.Stat(seen); statErr == nil {
				t.Fatalf("%s reached the legacy route with a socket present", verb)
			}
		})
	}
}

// A supervisor that died without removing its socket leaves the name behind with nobody listening: the dial is refused. That is
// "no resident", not an untrusted endpoint, so both reads take the legacy route (a default-on socket makes this case ordinary).
func TestLookAndScreenshotWithADeadControlSocketTakeTheLegacyRoute(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
	pid := os.Getpid()
	state := sealedKitShapedState(t, map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
		"t_up": 5.0, "supervisor_pid": pid})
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
	wrapper := filepath.Join(state, "wrapper")
	must(t, os.WriteFile(wrapper, []byte("#!/bin/sh\necho '{\"ok\": true, \"legacy\": true}'\n"), 0o700)) //nolint:gosec // private test wrapper
	bridge := &legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: wrapper}}
	for _, verb := range []string{"look", "screenshot"} {
		t.Run(verb, func(t *testing.T) {
			args, decodeErr := service.SchemaDecoder(catalog(), verb)(json.RawMessage(`{}`))
			must(t, decodeErr)
			var stdout bytes.Buffer
			call := &service.Call{Verb: wire.VerbName(verb), Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &stdout, Stderr: &bytes.Buffer{},
				Commit: func() error { return nil }, Principal: local.Principal{UID: uid, Role: local.RoleService}}
			outcome := observationHandlers(state, bridge, uid)[verb](t.Context(), call)
			if outcome.Err != nil || outcome.Code != 0 || !strings.Contains(stdout.String(), `"legacy": true`) {
				t.Fatalf("outcome %+v, stdout %q: a dead socket must be served by the legacy route", outcome, stdout.String())
			}
		})
	}
}
