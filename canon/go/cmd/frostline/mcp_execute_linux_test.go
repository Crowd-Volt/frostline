//go:build linux

package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/codemode/run"
	"frostline/session"
)

// executeCore stands in for the core an execute's inner calls reach: it answers `device list` with one device and keeps every
// call it was sent.
type executeCore struct {
	socket string
	calls  []wire.Call
	mu     sync.Mutex
}

func newExecuteCore(t *testing.T, device string) *executeCore {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "flx") //nolint:usetesting // Short Unix socket path on CI.
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	core := &executeCore{socket: filepath.Join(dir, "core.sock")}
	ctx, cancel := context.WithCancel(context.Background())
	listener, err := listenTestSocket(ctx, core.socket)
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	t.Cleanup(func() { cancel(); _ = listener.Close() })
	go func() {
		for {
			if serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
				core.mu.Lock()
				core.calls = append(core.calls, *call)
				core.mu.Unlock()
				reply, code := "{\"ok\":false}\n", 1
				if call.Verb == "device list" {
					reply, code = `{"ok":true,"devices":[{"device":"`+device+`"}]}`+"\n", 0
				}
				if err := conn.Send(wire.Out{B64: []byte(reply)}); err != nil {
					return err
				}
				return conn.Send(wire.Exit{Code: code})
			}) != nil && ctx.Err() != nil {
				return
			}
		}
	}()
	return core
}

func (c *executeCore) seen() []wire.Call {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]wire.Call(nil), c.calls...)
}

// serveExecute serves one MCP connection (argv) that runs script through execute, its run's state under state, its inner calls
// to core; the response's text.
func serveExecute(t *testing.T, state string, core *executeCore, argv []string, script string) string {
	t.Helper()
	t.Setenv("XDG_STATE_HOME", state) // the run's locks (run.StateDir)
	t.Setenv(session.Env, "")
	t.Setenv("FROSTLINE_MCP_CHILD", "")
	t.Setenv("FROSTLINE_RUN_ID", "")
	t.Setenv("FROSTLINE_DEVICE", "")
	quoted, err := json.Marshal(script)
	if err != nil {
		t.Fatal(err)
	}
	requests := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":` + string(quoted) + `}}}` + "\n"
	app, stdout, stderr := mcpApp(t, state, "/bin/true", requests)
	app.client = local.Client{Socket: core.socket}
	if code := app.run(t.Context(), argv); code != 0 {
		t.Fatalf("%v: serve %d %s", argv, code, stderr.String())
	}
	if strings.Contains(stdout.String(), `\"error\":\"disabled\"`) {
		t.Skip("Code Mode is disabled on this host (" + run.PolicyFile + ")")
	}
	return stdout.String()
}

// ranOn says whether a run took device's run lock in state: the execute's run was made for that device.
func ranOn(state, device string) bool {
	_, err := os.Stat(filepath.Join(state, "frostline", "run-dev-"+run.DeviceKey(device)+".lock"))
	return err == nil
}

// TestServedExecuteRunsTheFrontAsAnMCPChild checks what an execute's run receives in this process: the script (one that names
// d.all asks the device list before its first call, one that does not asks nothing), the session's device, and, on every inner
// call, the run's custody and the session id.
func TestServedExecuteRunsTheFrontAsAnMCPChild(t *testing.T) {
	state := t.TempDir()
	core := newExecuteCore(t, "sim-9")
	response := serveExecute(t, state, core, []string{"--device", "sim-9", "mcp", "--name", "agent2"}, "return 2")
	if !strings.Contains(response, `\"cmd\":\"run\"`) || len(core.seen()) != 0 {
		t.Fatalf("a script naming no device list made calls %v; response %s", core.seen(), response)
	}
	if !ranOn(state, "sim-9") || ranOn(state, "a-agent2") {
		t.Fatalf("the run was not made for sim-9; response %s", response)
	}
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	// the named device is the session's for the core's custody check (session.Store.Owners)
	if owners := store.Owners("sim-9"); len(owners) != 1 || owners[0] != "agent2" {
		t.Fatalf("owners of sim-9 = %v, want [agent2]", owners)
	}
	serveExecute(t, state, core, []string{"--device", "sim-9", "mcp", "--name", "agent2"}, "return d.all(() => 2)")
	calls := core.seen()
	if len(calls) != 1 {
		t.Fatalf("inner calls %+v, want the one device list", calls)
	}
	call := calls[0]
	if call.Verb != "device list" || call.Session != "agent2" || call.Origin != wire.OriginCodeMode || !call.RunOwnerOnly {
		t.Fatalf("inner call verb %q session %q origin %q run custody %v", call.Verb, call.Session, call.Origin, call.RunOwnerOnly)
	}
	// the environment the server gives its tool calls, its runs' inner calls among them, marks them the MCP session's: search's
	// device list is a call the server still starts as its own child, which reads it
	dir := t.TempDir()
	self, record := filepath.Join(dir, "frostline"), filepath.Join(dir, "env")
	front := "#!/bin/sh\n[ \"$1\" = --json ] || exit 0\nprintf 'child=%s session=%s\\n' \"$FROSTLINE_MCP_CHILD\" \"$FROSTLINE_SESSION\" > " + record +
		"\necho '{\"ok\":true,\"devices\":[]}'\n"
	if err = os.WriteFile(self, []byte(front), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	search := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"tap"}}}` + "\n"
	app, _, stderr := mcpApp(t, state, self, search)
	if code := app.run(t.Context(), []string{"--device", "sim-9", "mcp", "--name", "agent2"}); code != 0 {
		t.Fatalf("serve %d %s", code, stderr.String())
	}
	if data, err := os.ReadFile(record); err != nil || string(data) != "child=1 session=agent2\n" { //nolint:gosec // the test's own file
		t.Fatalf("a tool call's environment %q (%v)", data, err)
	}
}

// An MCP agent session's execute always names a device: its own a-ID when the connection names none (frostline mcp --session),
// never no device, so the core's rule for the session started without --device (custody.go soloRefusal) never meets an agent's
// normal path. A connection that names solo (frostline mcp --device solo) makes that session the agent session's own.
func TestAnMCPSessionsExecuteAlwaysNamesItsDevice(t *testing.T) {
	for _, connect := range []struct {
		id, device, owned string
		argv              []string
	}{
		{"agent3", "a-agent3", "", []string{"mcp", "--session", "agent3"}},
		{"agent4", "solo", "solo", []string{"--device", "solo", "mcp", "--session", "agent4"}},
	} {
		state := t.TempDir()
		response := serveExecute(t, state, newExecuteCore(t, connect.device), connect.argv, "return 2")
		if !ranOn(state, connect.device) || ranOn(state, "") {
			t.Fatalf("%v: the run was not made for %s; response %s", connect.argv, connect.device, response)
		}
		if connect.owned == "" {
			continue
		}
		store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
		if err != nil {
			t.Fatal(err)
		}
		if role, _ := store.Holding(session.ID(connect.id), connect.owned); role != "session" {
			t.Fatalf("%v: the session does not hold %s: role %q", connect.argv, connect.owned, role)
		}
	}
}
