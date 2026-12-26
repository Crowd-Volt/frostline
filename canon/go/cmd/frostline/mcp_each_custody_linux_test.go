//go:build linux

package main

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/service"
	"frostline/session"
)

// custodyCore is the real box service with the account's agent session book (custody.go): it keeps the session and device of
// every tap that reached its handler, so past custody.
type custodyCore struct {
	book *session.Store
	sock string
	taps []string
	mu   sync.Mutex
}

func newCustodyCore(t *testing.T, state string) *custodyCore {
	t.Helper()
	book, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	core := &custodyCore{book: book}
	handlers := map[string]service.Handler{
		"device list": func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Result: json.RawMessage(`{"ok":true,"devices":[{"device":"solo"}]}`)}, nil
		},
		"tap": func(_ context.Context, c *service.Request) (service.Reply, error) {
			core.mu.Lock()
			core.taps = append(core.taps, c.Session+"@"+string(c.Device))
			core.mu.Unlock()
			return service.Reply{Result: json.RawMessage(`{"ok":true,"cmd":"tap"}`)}, nil
		},
	}
	core.sock = serveTestService(t, handlers, &service.Config{
		AgentSessions: book.WithCurrent(func(string) (string, bool) { return "", false })})
	return core
}

// take is the taps since the last take.
func (c *custodyCore) take() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	taps := c.taps
	c.taps = nil
	return taps
}

// left waits until the keeper of session id has written that its connection is gone. The keeper outlives `frostline mcp` by design and
// writes that a moment after it: into the test's folder, which could not be removed then. It writes nothing more until the grace is over.
func (c *custodyCore) left(t *testing.T, id session.ID) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(5 * time.Millisecond) {
		if record := c.book.Read(id); record != nil && record.GoneAt != nil {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("the keeper of session %s never wrote that its connection is gone: %+v", id, c.book.Read(id))
		}
	}
}

// eachKit is a kit folder whose front is a copy of the test binary (the front reads its kit from its own path) and whose worker
// is FROSTLINE_TEST_GORU's (the jail lane of tools/check.py builds it); a skip without one. Every process of the kit's front is
// the real front (testPipeFront) on CORE.
func eachKit(t *testing.T, core string) (front string, environ []string) {
	t.Helper()
	goru := os.Getenv("FROSTLINE_TEST_GORU")
	if goru == "" {
		t.Skip("requires a built frostline-goru worker (FROSTLINE_TEST_GORU)")
	}
	kit, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	testBinary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	front = filepath.Join(kit, "libexec", "frostline-client", "frostline-linux-arm64") // kithome's front path, on every arch
	tools := filepath.Join(kit, "stack", "tools")
	for from, to := range map[string]string{testBinary: front, goru: filepath.Join(tools, "frostline-goru"),
		goru + ".sha256": filepath.Join(tools, "frostline-goru.sha256")} {
		data, readErr := os.ReadFile(from) //nolint:gosec // the test's own binaries
		if readErr != nil {
			t.Skipf("requires a pinned frostline-goru worker: %v", readErr)
		}
		if err = os.MkdirAll(filepath.Dir(to), 0o700); err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(to, data, 0o700); err != nil { //nolint:gosec // executables of the test's kit
			t.Fatal(err)
		}
	}
	return front, []string{testFrontCore + "=" + core, testFrontSelf + "=" + front}
}

// SEC-3192 F1: `frostline mcp` runs its session's scripts in its own process, whose environment names no session (an anonymous
// connection, --session, every piped one) or another. fl.each starts `_each` with the run's environment, so each child run's
// calls reach the core as the MCP session's: custody refuses its fl.each on the person's own device (the session started
// without --device, solo), which that session does not name, and lets it drive the session's own device. Before the fix the
// child runs' calls came as no session's (or the other one's): solo was driven, and the session's own device was refused as
// another session's.
//
// The whole chain is real: the kit's front serving `frostline mcp` and running its execute in process, its broker and contained
// worker, the front's `_each` and each child `frostline run` with their own workers and inner calls, and the real service's
// custody over the account's real agent session book.
func TestAnMCPSessionsFlEachCarriesItsSessionToCustody(t *testing.T) {
	state := t.TempDir()
	core := newCustodyCore(t, state)
	front, marks := eachKit(t, core.sock)
	// one device at a time: a run and one child run are within the run limit of any box
	script := `const tap = () => { d.tap(10, 20); return 1 };
return [fl.each(["solo"], tap), fl.each([d], tap)].flatMap(r => r.devices.map(x => [x.device, x.ok, x.ok ? x.value : x.message]));`
	quoted, err := json.Marshal(script)
	if err != nil {
		t.Fatal(err)
	}
	requests := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":` + string(quoted) + `}}}` + "\n"
	for _, named := range []string{"", "intruder"} { // the server's own environment names no session, or another one
		command := exec.CommandContext(t.Context(), front, "mcp", "--name", "agent2") // #nosec G204 -- the test's own kit
		command.Env = append([]string{"PATH=/usr/bin:/bin", "HOME=" + t.TempDir(), "USER=alice", "XDG_STATE_HOME=" + state,
			"FROSTLINE_STATE=" + state, session.Env + "=" + named}, marks...)
		for _, name := range []string{"XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"} { // unset stays unset: the worker has a default for that alone
			if value, set := os.LookupEnv(name); set {
				command.Env = append(command.Env, name+"="+value)
			}
		}
		command.Stdin = strings.NewReader(requests)
		var stderr strings.Builder
		command.Stderr = &stderr
		out, runErr := command.Output()
		response := string(out)
		if runErr != nil {
			t.Fatalf("serve: %v %s", runErr, stderr.String())
		}
		core.left(t, "agent2")
		switch {
		case strings.Contains(response, `\"error\":\"disabled\"`):
			t.Skip("Code Mode is disabled on this host")
		case strings.Contains(response, `\"error\":\"sandbox-unavailable\"`):
			t.Skipf("the contained worker cannot start here: %s", response)
		}
		taps := core.take()
		if len(taps) != 1 || taps[0] != "agent2@a-agent2" {
			t.Fatalf("%q: taps past custody %q, want only the session's own device; response %s", named, taps, response)
		}
		// solo is refused by the rule for the person's own device; the session's own device is never refused by custody
		if !strings.Contains(response, `[\"solo\",false,\"Step 1 (line 1) failed: d.tap: the device started without --device (solo) is the person's, and this call is agent session agent2's`) ||
			!strings.Contains(response, `[\"a-agent2\",`) || strings.Contains(response, "another agent session") {
			t.Fatalf("%q: fl.each rows: %s", named, response)
		}
	}
}
