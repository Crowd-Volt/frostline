package main

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/refusal"
	"frostline/schema"
	"frostline/service"
)

func TestCallerRefusalBeforeSocket(t *testing.T) {
	for _, test := range []struct {
		name string
		kind string
		args []string
	}{
		{"restricted dispatch", "permission", []string{"_dispatch", "--", "forward", "add"}},
		{"removed svc", "removed", []string{"svc", "ls"}},
		{"removed recipe", "removed", []string{"recipe", "x"}},
		{"removed dev", "removed", []string{"dev"}},
		{"removed exec", "removed", []string{"exec", "--", "ls"}},
		{"removed job wait", "removed", []string{"wait", "--for=job:x"}},
		{"app argument URL", "usage", []string{"up", "Settings", "--app-arg=https://example.com/?q=secret"}},
		{"hidden member command", "permission", []string{"_read-run", "x"}},
		{"hidden member dispatch", "permission", []string{"_dispatch", "--", "_read-run", "x"}},
		{"dev overlay", "permission", []string{"--dev-overlay", "/tmp/no-such-folder", "up", "Settings"}},
	} {
		t.Run(test.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
				isTeam: func() bool { return true }, lookupEnv: func(key string) (string, bool) { return "", key == "FROSTLINE_RUN_ID" },
				client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
			if status := app.run(t.Context(), test.args); status != 2 {
				t.Fatalf("status %d, stderr %s", status, stderr.String())
			}
			var reply struct {
				Kind string `json:"error"`
			}
			if err := json.Unmarshal(stdout.Bytes(), &reply); err != nil || reply.Kind != test.kind {
				t.Fatalf("expected %s, got %s (%v)", test.kind, stdout.String(), err)
			}
		})
	}
}

// A removed verb or flag answers, as a team member would type it, with the command that does its job now.
func TestRemovedSpellingsNameTheirReplacement(t *testing.T) {
	for _, test := range []struct {
		line string
		want string
	}{
		{"use d2", "--device NAME"},
		{"session start", "export FROSTLINE_DEVICE=NAME"},
		{"explore Wikipedia --out /tmp/x", "frostline run check.ts"},
		{"strip /tmp/take", "frostline record DIR --seconds N --strip"},
		{"capture /tmp/clip --app A --flow f.yaml", "frostline record DIR --seconds N --video"},
		{"locate the-past-tab", "frostline look --only buttons"},
		{"tap --locate past", "frostline tap REF"},
		{"type --locate=user alice", "frostline look --only buttons"},
		{"wait-home --timeout 60", "frostline wait --for first-ui"},
		{"do steps.json", "frostline flow FILE.yaml"},
		{"double-tap 201 437", "frostline tap X Y --count 2"},
		{"hold 105 165 --ms 20s", "frostline swipe X1 Y1 X2 Y2 MS --hold MS"},
		{"recipe save login", "frostline flow FILE"},
		{"up MyApp --metro", "frostline rn up APP --port PORT"},
		{"up MyApp --metro-url=127.0.0.1:8081", "frostline rn up APP --port PORT"},
		{"add MyApp.app --metro-url 127.0.0.1:8081", "`frostline add PATH`, then `frostline rn up APP --port PORT`"},
	} {
		t.Run(test.line, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
				lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return true },
				isService: func() bool { return false }, uid: func() int { return 1000 },
				exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
				legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
				client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
			if status := app.run(t.Context(), append(strings.Fields(test.line), "--json")); status != 2 {
				t.Fatalf("status %d, stderr %s", status, stderr.String())
			}
			var reply struct {
				Kind    string `json:"error"`
				Message string `json:"message"`
			}
			if err := json.Unmarshal(stdout.Bytes(), &reply); err != nil || reply.Kind != "removed" || !strings.Contains(reply.Message, test.want) {
				t.Fatalf("%s: %s (%v)", test.line, stdout.String(), err)
			}
		})
	}
	if text := refusal.Removed([]string{"type", "--", "--locate"}); text != "" {
		t.Fatalf("typed text read as a flag: %q", text)
	}
	if text := refusal.Removed([]string{"up", "MyApp", "--", "--metro"}); text != "" {
		t.Fatalf("an app's own word read as a flag: %q", text)
	}
}

// `rn` is a front verb: its help comes from the front on a box, with no kit file and no Python.
func TestRNHelpIsAnsweredByTheFront(t *testing.T) {
	for _, line := range []string{"help rn", "rn help", "rn --help", "rn up --help"} {
		t.Run(line, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
				lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return false },
				isService: func() bool { return false }, uid: func() int { return 1000 },
				exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
				legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
				client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
			if status := app.run(t.Context(), strings.Fields(line)); status != 0 || !strings.Contains(stdout.String(), "example: frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home") ||
				!strings.Contains(stdout.String(), "Frostline starts no Metro") || strings.Contains(stdout.String(), "with a local Metro packager") {
				t.Fatalf("status %d: %s%s", status, stdout.String(), stderr.String())
			}
		})
	}
	if asksForRNHelp([]string{"rn", "up", "MyApp", "--", "--help"}) || asksForRNHelp([]string{"help", "up"}) || asksForRNHelp([]string{"rn", "up"}) {
		t.Fatal("not a help request")
	}
}

func TestExtensionConsumesOnlyPrefixFlags(t *testing.T) {
	name, argv, device, jsonMode := extensionCommand([]string{"--device=outer", "--json", "my-ext", "-v", "--device=inner"})
	if name != "my-ext" || device != "outer" || !jsonMode || len(argv) != 3 || argv[1] != "-v" || argv[2] != "--device=inner" {
		t.Fatalf("extension command %q %q %q %t", name, argv, device, jsonMode)
	}
	for _, invalid := range []string{"Upper", "1abc", "x_y"} {
		if name, _, _, _ := extensionCommand([]string{invalid}); name != "" {
			t.Fatalf("accepted extension name %q", name)
		}
	}
}

func TestRunDispatchesDevicesToSocket(t *testing.T) {
	for _, test := range []struct {
		name   string
		device wire.DeviceID
		argv   []string
		team   bool
	}{
		{"plain verb on team context", "contextdev", []string{"devices", "--json"}, true},
		{"leading device overrides context", "selected", []string{"--device", "selected", "devices", "--json"}, true},
		{"leading equals form", "selected", []string{"--device=selected", "devices", "--json"}, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
			defer cancel()
			dir, dirErr := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // Short Unix socket path on CI.
			if dirErr != nil {
				t.Fatal(dirErr)
			}
			defer func() { _ = os.RemoveAll(dir) }()
			path := filepath.Join(dir, "core.sock")
			listener, err := listenTestSocket(ctx, path)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			received := make(chan error, 1)
			go func() { received <- replyToDevices(listener, test.device) }()
			var stdout, stderr bytes.Buffer
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(key string) string {
				if key == "FROSTLINE_DEVICE" {
					return "contextdev"
				}
				return ""
			},
				isTeam: func() bool { return test.team }, lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: path}}
			if code := app.run(ctx, test.argv); code != 17 {
				t.Fatalf("code %d, stderr %s", code, stderr.String())
			}
			if serverErr := <-received; serverErr != nil {
				t.Fatal(serverErr)
			}
			if stdout.String() != "{\"ok\":false}\n" {
				t.Fatalf("wrong reply %q", stdout.String())
			}
		})
	}
}

func replyToDevices(listener net.Listener, device wire.DeviceID) error {
	return serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
		if call.Verb != "devices" || call.Device != device || call.Output != wire.OutputJSON {
			return errors.New("invalid devices call")
		}
		if err := conn.Send(wire.Out{B64: []byte("{\"ok\":false}\n")}); err != nil {
			return err
		}
		return conn.Send(wire.Exit{Code: 17})
	})
}

func serveTestCall(listener net.Listener, reply func(*wire.Conn, *wire.Call) error) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return errors.New("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	frame, _, err := conn.Recv()
	if err != nil {
		return err
	}
	call, ok := frame.(wire.Call)
	if !ok {
		return errors.New("expected call frame")
	}
	return reply(conn, &call)
}

func TestInstalledKitIgnoresCallerHomeOverride(t *testing.T) {
	want := configuredKit()
	t.Setenv("FROSTLINE_HOME", t.TempDir())
	if got := configuredKit(); got != want {
		t.Fatalf("kit = %q, want installed path %q", got, want)
	}
}

func TestInternalScreenshotPublishesThroughSymlinkedAncestor(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	folder, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	socketDir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(socketDir) }()
	socket := filepath.Join(socketDir, "core.sock")
	target := filepath.Join(folder, "shot.png")
	link := filepath.Join(t.TempDir(), "output")
	if linkErr := os.Symlink(folder, link); linkErr != nil {
		t.Fatal(linkErr)
	}
	callerTarget := filepath.Join(link, "shot.png")
	listener, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	fixture, err := os.CreateTemp(folder, "artifact")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fixture.Close() }()
	const payload = "screenshot bytes"
	if _, writeErr := fixture.WriteString(payload); writeErr != nil {
		t.Fatal(writeErr)
	}
	received := make(chan error, 1)
	go func() {
		received <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			var args struct{ Path string }
			if decodeErr := json.Unmarshal(call.Args, &args); decodeErr != nil {
				return decodeErr
			}
			if call.Verb != "screenshot" || args.Path != target {
				return errors.New("expected screenshot with its absolute caller path")
			}
			artifact := wire.Artifact{Name: "path", Kind: wire.ArtifactFile, Size: int64(len(payload)), Mode: 0o600}
			if sendErr := conn.Send(artifact, fixture); sendErr != nil {
				return sendErr
			}
			return conn.Send(wire.Exit{Code: 0})
		})
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: socket}}
	if code := callParsed(ctx, t, &app, []string{"screenshot", callerTarget}, true); code != 0 {
		t.Fatalf("code %d, stderr %s", code, stderr.String())
	}
	if serverErr := <-received; serverErr != nil {
		t.Fatal(serverErr)
	}
	got, err := os.ReadFile(target) // #nosec G304 -- path is under the test's private directory.
	if err != nil || string(got) != payload {
		t.Fatalf("published screenshot = %q (%v)", got, err)
	}
}

func listenTestSocket(ctx context.Context, path string) (net.Listener, error) {
	var config net.ListenConfig
	listener, err := config.Listen(ctx, "unix", path)
	if err != nil {
		return nil, err
	}
	unix, ok := listener.(*net.UnixListener)
	if !ok {
		_ = listener.Close()
		return nil, errors.New("expected Unix listener")
	}
	if senderErr := boxapi.PassSenders(unix); senderErr != nil {
		_ = listener.Close()
		return nil, senderErr
	}
	return listener, nil
}

func TestUnadmittedVerbsKeepLegacyArguments(t *testing.T) {
	for _, args := range [][]string{
		{"setup", "--status"},
		{}, {"--help"}, {"-h"}, {"help"}, {"help", "--json"}, {"help", "status"}, {"_dispatch", "--", "update"},
		{"matrix"},
		{"flow", "--devices", "2", "x"},
		{"record", "--status", "/tmp/absent"},
		{"ocr", "Continue"},
		{"push-file", "Demo", "/caller/file"}, {"push-file", "/caller/Demo.app", "/caller/directory"},
		{"--device", "named", "snapshot", "list"},
	} {
		var legacyArgs []string
		app := frontend{stdout: io.Discard, stderr: io.Discard, getenv: func(string) string { return "" },
			isTeam: func() bool { return true }, lookupEnv: func(string) (string, bool) { return "", false },
			legacy:    func(_ string, args []string) int { legacyArgs = args; return 23 },
			extension: func(*extensionCall) (int, bool) { return 0, false }}
		want := args
		if len(args) > 0 && args[0] == "_dispatch" {
			want = args[2:]
		}
		if result := app.run(t.Context(), args); result != 23 || !slices.Equal(legacyArgs, want) {
			t.Fatalf("legacy dispatch of %v returned %d and passed %v", args, result, legacyArgs)
		}
	}
}

func TestWireOrigin(t *testing.T) {
	for _, tc := range []struct {
		name      string
		origin    wire.Origin
		markers   []string
		ownerOnly bool
	}{
		{name: "cli", origin: wire.OriginCLI},
		{name: "code", markers: []string{"FROSTLINE_RUN_ID"}, origin: wire.OriginCodeMode, ownerOnly: true},
		{name: "mcp-auth", markers: []string{"FROSTLINE_MCP_RUN_AUTH"}, origin: wire.OriginMCP, ownerOnly: true},
		{name: "mcp-stdio", markers: []string{"FROSTLINE_MCP_CHILD"}, origin: wire.OriginMCP, ownerOnly: true},
		{name: "serve", markers: []string{"FROSTLINE_SERVE_CHILD"}, origin: wire.OriginServe},
		{name: "serve-code", markers: []string{"FROSTLINE_SERVE_CHILD", "FROSTLINE_RUN_ID"}, origin: wire.OriginServe, ownerOnly: true},
		{name: "ssh", markers: []string{"SSH_ORIGINAL_COMMAND"}, origin: wire.OriginSSHForced},
		{name: "journal", markers: []string{"FROSTLINE_JOURNAL_VIA"}, origin: wire.OriginJournal},
		{name: "gated", markers: []string{"FROSTLINE_GATED"}, origin: wire.OriginGated},
		{name: "extension", markers: []string{"FROSTLINE_EXTENSION_CHILD"}, origin: wire.OriginExtension},
	} {
		t.Run(tc.name, func(t *testing.T) {
			code, _ := fakeDispatch(t, tc.markers, []string{"devices"}, func(conn *wire.Conn, call *wire.Call) error {
				if call.Origin != tc.origin || call.RunOwnerOnly != tc.ownerOnly {
					return fmt.Errorf("call origin/custody = %q/%t, want %q/%t", call.Origin, call.RunOwnerOnly, tc.origin, tc.ownerOnly)
				}
				return conn.Send(wire.Exit{Code: 0})
			})
			if code != 0 {
				t.Fatalf("devices exit = %d", code)
			}
		})
	}
}

func TestCoreRefusalDoesNotFallback(t *testing.T) {
	const denial = "{\"ok\":false,\"error\":\"permission\"}\n"
	code, out := fakeDispatch(t, []string{"FROSTLINE_RUN_ID"}, []string{"devices"}, func(conn *wire.Conn, call *wire.Call) error {
		if call.Verb != "devices" || call.Origin != wire.OriginCodeMode || !call.RunOwnerOnly {
			return errors.New("expected devices request with Code Mode custody")
		}
		if err := conn.Send(wire.Out{B64: []byte(denial)}); err != nil {
			return err
		}
		return conn.Send(wire.Exit{Code: 2})
	})
	if code != 2 || out != denial {
		t.Fatalf("devices exit = %d, stdout = %q", code, out)
	}
}

func fakeDispatch(t *testing.T, markers, argv []string, reply func(*wire.Conn, *wire.Call) error) (int, string) {
	t.Helper()
	return fakeDispatchWithInput(t, markers, argv, nil, false, reply)
}

func fakeDispatchWithInput(t *testing.T, markers, argv []string, input io.Reader, coreOnly bool, reply func(*wire.Conn, *wire.Call) error) (int, string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	path := filepath.Join(dir, "core.sock")
	listener, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	done := make(chan error, 1)
	go func() { done <- serveTestCall(listener, reply) }()
	var stdout, stderr bytes.Buffer
	app := frontend{legacy: func(string, []string) int { t.Error("unexpected legacy fallback"); return 125 }, stdin: input, stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(key string) (string, bool) {
			return "present", slices.Contains(markers, key)
		}, client: local.Client{Socket: path}}
	var code int
	if coreOnly {
		code = callParsed(ctx, t, &app, argv, false)
	} else {
		code = app.run(ctx, argv)
	}
	select {
	case serveErr := <-done:
		if serveErr != nil {
			t.Fatal(serveErr)
		}
	case <-ctx.Done():
		t.Fatalf("fake core did not receive a call, status %d, stderr %s", code, stderr.String())
	}
	return code, stdout.String()
}

func callParsed(ctx context.Context, t *testing.T, app *frontend, argv []string, dispatchOnly bool) int {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := argparse.Parse(&catalog, argv, argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	return app.callCore(ctx, &catalog, parsed, callTarget{}, wire.TTY{}, wire.OriginCLI, dispatchOnly)
}

func TestFlowEnvDoesNotEnterLegacyArgvOrCallJournal(t *testing.T) {
	dir := t.TempDir()
	envFile := filepath.Join(dir, "flow.env")
	if err := os.WriteFile(envFile, []byte("TOKEN='private file value'\nFILE_ONLY=yes\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	tools, err := filepath.Abs("../../../stack/tools")
	if err != nil {
		t.Fatal(err)
	}
	const secret = "explicit-secret-fixture"
	flowFile := filepath.Join(dir, "flow.yaml")
	if writeErr := os.WriteFile(flowFile, []byte("appId: x\n---\n- back\n"), 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	args := []string{"flow", flowFile, "--env-file", envFile, "-e", "TOKEN=older",
		"--env=TOKEN=" + secret}
	code, _ := fakeDispatchWithInput(t, nil, args, nil, true, func(conn *wire.Conn, call *wire.Call) error {
		var request schema.RawArgs
		if decodeErr := json.Unmarshal(call.Args, &request); decodeErr != nil {
			return decodeErr
		}
		_, hasFileArg := request["env_file"]
		_, hasEnvArg := request["env"]
		if call.Verb != "flow" || hasFileArg || hasEnvArg || len(call.FDs) != 1 ||
			call.FlowEnv["TOKEN"] != secret || call.FlowEnv["FILE_ONLY"] != "yes" {
			return errors.New("expected both sources in typed flow env with no env arguments")
		}
		decoded, decodeErr := service.SchemaDecoder(&catalog, "flow")(call.Args)
		if decodeErr != nil {
			return decodeErr
		}
		argv := append([]string{"flow", "--env-file=-"}, decoded.Argv()...)
		if strings.Contains(strings.Join(argv, " "), secret) {
			return errors.New("explicit flow env value entered legacy argv")
		}
		if journalErr := checkFlowCallJournal(t.Context(), tools, dir, secret, argv); journalErr != nil {
			return journalErr
		}
		return conn.Send(wire.Exit{Code: 0})
	})
	if code != 0 {
		t.Fatalf("flow exit = %d", code)
	}
}

// Use the actual legacy transcript writer with the argv produced by the service codec.
func checkFlowCallJournal(ctx context.Context, tools, dir, secret string, argv []string) error {
	const transcript = `
import os
from pathlib import Path
import frostline_core as core

run = Path(os.environ["FLOW_TEST_RUN"])
core.read_session_raw = lambda: {"run": str(run)}  # the session record lives in the core's store: stand in for it
core.transcript({"cmd": "flow", "ok": True})
`
	pythonArgs := append([]string{"-B", "-c", transcript}, argv...)
	command := exec.CommandContext(ctx, "/usr/bin/python3", pythonArgs...) //nolint:gosec // fixed interpreter and fixture code
	command.Env = append(os.Environ(), "PYTHONPATH="+tools, "FLOW_TEST_RUN="+dir, "FROSTLINE_HOME="+filepath.Dir(tools), "FROSTLINE_STATE="+dir)
	command.Stderr = os.Stderr
	if err := command.Run(); err != nil {
		return fmt.Errorf("write legacy call journal: %w", err)
	}
	data, err := os.ReadFile(filepath.Join(dir, "agent-calls.jsonl")) // #nosec G304 -- test-owned journal in a private fixture directory.
	if err != nil {
		return fmt.Errorf("read legacy call journal: %w", err)
	}
	if !bytes.Contains(data, []byte(`"argv":["flow"]`)) || bytes.Contains(data, []byte(secret)) {
		return errors.New("legacy flow journal is missing its argv or contains an explicit env value")
	}
	return nil
}

func TestDeferredRecordPublishesDirectoryFromWirePipe(t *testing.T) {
	parent, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(parent, "take")
	content := strings.Repeat("x", 128<<10)
	var archive bytes.Buffer
	tarWriter := tar.NewWriter(&archive)
	if headerErr := tarWriter.WriteHeader(&tar.Header{Name: "frames.json", Mode: 0o600, Size: int64(len(content))}); headerErr != nil {
		t.Fatal(headerErr)
	}
	if _, writeErr := tarWriter.Write([]byte(content)); writeErr != nil {
		t.Fatal(writeErr)
	}
	if closeErr := tarWriter.Close(); closeErr != nil {
		t.Fatal(closeErr)
	}
	code, _ := fakeDispatchWithInput(t, nil, []string{"record", "--stop", target}, nil, true, func(conn *wire.Conn, call *wire.Call) error {
		if call.Verb != "record" {
			return errors.New("expected record call")
		}
		reader, writer, pipeErr := os.Pipe()
		if pipeErr != nil {
			return pipeErr
		}
		defer func() { _ = reader.Close() }()
		defer func() { _ = writer.Close() }()
		frame := wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(archive.Len())}
		if sendErr := conn.Send(frame, reader); sendErr != nil {
			return sendErr
		}
		_, writeErr := archive.WriteTo(writer)
		if streamErr := errors.Join(writeErr, writer.Close()); streamErr != nil {
			return streamErr
		}
		return conn.Send(wire.Exit{Code: 0})
	})
	if code != 0 {
		t.Fatalf("record exit = %d", code)
	}
	data, err := os.ReadFile(filepath.Join(target, "frames.json")) // #nosec G304 -- test-owned recording
	if err != nil || string(data) != content {
		t.Fatalf("published recording has %d bytes, read error %v", len(data), err)
	}
}

func TestTypeStreamsStdinOnlyForSecret(t *testing.T) {
	const text = "synthetic input\n"
	for _, test := range []struct {
		name   string
		argv   []string
		secret bool
	}{
		{"secret", []string{"type", "--secret"}, true},
		{"plain", []string{"type", "plain"}, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			code, _ := fakeDispatchWithInput(t, nil, test.argv, strings.NewReader(text), true, func(conn *wire.Conn, call *wire.Call) error {
				if call.Verb != "type" || bytes.Contains(call.Args, []byte(text)) {
					return errors.New("expected a type call without stdin in argv")
				}
				var received bytes.Buffer
				for {
					frame, _, recvErr := conn.Recv()
					if recvErr != nil {
						return recvErr
					}
					switch frame := frame.(type) {
					case wire.Stdin:
						received.Write(frame.B64)
					case wire.StdinEOF:
						if (test.secret && received.String() != text) || (!test.secret && received.Len() != 0) {
							return errors.New("incorrect type stdin delivery")
						}
						return conn.Send(wire.Exit{Code: 0})
					case wire.Call, wire.Accepted, wire.Event, wire.Out, wire.Err, wire.Artifact, wire.Exit, wire.Cancel, wire.Chunk:
						return errors.New("unexpected type input frame")
					}
				}
			})
			if code != 0 {
				t.Fatalf("type exit = %d", code)
			}
		})
	}
}

func TestJSONUsageReplyUsesStdout(t *testing.T) {
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return true }, lookupEnv: func(string) (string, bool) { return "", false }}
	if code := app.run(t.Context(), []string{"devices", "--not-a-device-option", "--json"}); code != 2 {
		t.Fatalf("usage exit = %d", code)
	}
	var reply struct {
		Error string `json:"error"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &reply); err != nil || reply.Error != "usage" || stderr.Len() != 0 {
		t.Fatalf("expected usage JSON on stdout, got stdout %q and stderr %q", stdout.String(), stderr.String())
	}
}

func TestLegacyFallbackRatchet(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var fallback []string
	for verb, spec := range catalog.Verbs {
		parent, _, _ := strings.Cut(verb, " ")
		status, known := schema.CoreRoute(parent)
		if !known {
			t.Errorf("catalog verb %q has no route entry", verb)
		}
		for _, alias := range spec.Aliases {
			if aliasStatus, aliasKnown := schema.CoreRoute(alias); !aliasKnown || aliasStatus != status {
				t.Errorf("alias %q route differs from %q", alias, verb)
			}
		}
		if verb == parent && !strings.HasPrefix(verb, "_") && status != schema.RoutePublic {
			fallback = append(fallback, verb)
		}
	}
	slices.Sort(fallback)
	data, err := os.ReadFile("testdata/legacy-verbs.txt")
	if err != nil {
		t.Fatal(err)
	}
	expected := strings.Fields(string(data))
	const fallbackLimit = 24
	if len(expected) != fallbackLimit || len(fallback) != fallbackLimit || !slices.Equal(expected, fallback) {
		t.Fatalf("fallback verbs (%d) = %v, want ratchet (%d) %v", len(fallback), fallback, len(expected), expected)
	}
}

func TestInstalledFrontPinsItsVersionedKit(t *testing.T) {
	const active = "/opt/frostline"
	const previous = "/opt/frostline-kits/old"
	const suffix = "/libexec/frostline-client/frostline-linux-arm64"
	if got := kitForExecutable(active, previous+suffix); got != previous {
		t.Fatalf("versioned front selected %q, want %q", got, previous)
	}
	if got := kitForExecutable(active, "/tmp/other"+suffix); got != active {
		t.Fatalf("uninstalled copy selected %q, want %q", got, active)
	}
}

func TestPublicScreenshotKeepsRelativeResultAndPublishesArtifact(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Chdir(dir)
	artifact, err := os.CreateTemp(dir, "frame")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = artifact.Close() }()
	const contents = "a captured frame"
	if _, writeErr := artifact.WriteString(contents); writeErr != nil {
		t.Fatal(writeErr)
	}
	code, out := fakeDispatchWithInput(t, nil, []string{"screenshot", "relative.png", "--json"}, nil, true, func(conn *wire.Conn, call *wire.Call) error {
		var args struct{ Path string }
		if decodeErr := json.Unmarshal(call.Args, &args); decodeErr != nil {
			return decodeErr
		}
		if args.Path != filepath.Join(dir, "relative.png") || call.Output != wire.OutputJSON {
			return errors.New("screenshot must retain an absolute service path and JSON output")
		}
		if sendErr := conn.Send(wire.Out{B64: []byte("{\"legacy\":true}\n")}); sendErr != nil {
			return sendErr
		}
		if sendErr := conn.Send(wire.Artifact{Name: "path", Kind: wire.ArtifactFile, Size: int64(len(contents))}, artifact); sendErr != nil {
			return sendErr
		}
		return conn.Send(wire.Exit{Code: 0})
	})
	if code != 0 || out != `{"ok": true, "cmd": "screenshot", "path": "relative.png", "message": null}`+"\n" {
		t.Fatalf("exit %d, reply %q", code, out)
	}
	data, err := os.ReadFile("relative.png")
	if err != nil || string(data) != contents {
		t.Fatalf("artifact %q, error %v", data, err)
	}
}

func TestPublicScreenshotKeepsNoSessionResult(t *testing.T) {
	code, out := fakeDispatchWithInput(t, nil, []string{"screenshot", "relative.png", "--json"}, nil, true, func(conn *wire.Conn, _ *wire.Call) error {
		if sendErr := conn.Send(wire.Out{B64: []byte(`{"ok":false,"error":"no-session","message":"no app","next":"frostline apps"}` + "\n")}); sendErr != nil {
			return sendErr
		}
		return conn.Send(wire.Exit{Code: 3})
	})
	if code != 3 || out != `{"ok": false, "cmd": "screenshot", "path": null, "error": "no-session", "message": "no app", "next": "frostline apps", "exit": 3}`+"\n" {
		t.Fatalf("exit %d, reply %q", code, out)
	}
}

func TestPublicScreenshotRejectsSuccessWithoutArtifact(t *testing.T) {
	path := filepath.Join(t.TempDir(), "missing.png")
	code, out := fakeDispatchWithInput(t, nil, []string{"screenshot", path, "--json"}, nil, true, func(conn *wire.Conn, _ *wire.Call) error {
		return conn.Send(wire.Exit{Code: 0})
	})
	if code != 125 || !strings.Contains(out, "the service returned no screenshot artifact") {
		t.Fatalf("exit %d, reply %q", code, out)
	}
}

func TestLauncherAllowlist(t *testing.T) {
	for _, input := range []string{"/tmp/frostline", "/usr/local/sbin/frostline-other", "/usr/local/sbin/../sbin/frostline", ""} {
		if got := wrapperPath(input); got != "/usr/local/bin/frostline" {
			t.Errorf("wrapperPath(%q) = %q", input, got)
		}
	}
	if got := wrapperPath("/usr/local/sbin/frostline\n"); got != "/usr/local/sbin/frostline" {
		t.Errorf("installed lab wrapper resolved to %q", got)
	}
}

func TestExtensionOriginMayForward(t *testing.T) {
	lookup := func(key string) (string, bool) { return "1", key == "FROSTLINE_EXTENSION_CHILD" }
	if callOrigin(lookup) != wire.OriginExtension || restrictedOrigin(lookup) {
		t.Fatal("extension origin must be allowed to invoke forward agent")
	}
}

func TestNestedDispatchIsRefused(t *testing.T) {
	var stderr bytes.Buffer
	app := frontend{stdout: io.Discard, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false },
		legacy: func(string, []string) int { t.Fatal("nested dispatch reached Python"); return 0 }}
	if code := app.run(t.Context(), []string{"_dispatch", "--", "_dispatch", "--", "devices"}); code != 1 || !strings.Contains(stderr.String(), errInternalUsage.Error()) {
		t.Fatalf("nested dispatch returned %d, stderr %q", code, stderr.String())
	}
}

func TestRestrictedOriginDoesNotHandOverTeamExtension(t *testing.T) {
	var stderr bytes.Buffer
	app := frontend{stdout: io.Discard, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return true }, lookupEnv: func(key string) (string, bool) { return "", key == "FROSTLINE_GATED" },
		legacy:    func(string, []string) int { t.Error("gated rn reached Python"); return 125 },
		extension: func(*extensionCall) (int, bool) { t.Error("gated rn ran an extension"); return 0, true },
		shipped:   func(string, string) bool { return false }}
	if code := app.run(t.Context(), []string{"rn", "up", "MyApp"}); code != 2 || !strings.Contains(stderr.String(), "direct shell") {
		t.Fatalf("gated rn returned %d, stderr %q", code, stderr.String())
	}
}

// `frostline rn` is answered by the front itself, for a team member as for the box owner: no extension, no Python.
func TestRNIsAnswered(t *testing.T) {
	for _, member := range []bool{true, false} {
		t.Setenv("XDG_STATE_HOME", t.TempDir())
		var stdout bytes.Buffer
		app := frontend{stdout: &stdout, stderr: io.Discard, getenv: func(string) string { return "" },
			home:   func() (string, error) { return t.TempDir(), nil },
			isTeam: func() bool { return member }, lookupEnv: func(string) (string, bool) { return "", false },
			legacy:    func(string, []string) int { t.Error("rn reached Python"); return 125 },
			extension: func(*extensionCall) (int, bool) { t.Error("rn ran an extension"); return 0, true }}
		for _, argv := range [][]string{
			{"--device", "d2", "rn", "status"},
			{"--device", "d2", "rn", "status", "--json"},
			{"--device", "d2", "--json", "rn", "status"},
		} {
			stdout.Reset()
			if code := app.run(t.Context(), argv); code != 1 || !strings.Contains(stdout.String(), "no RN session is running") {
				t.Fatalf("member %v: %q returned %d, stdout %q", member, argv, code, stdout.String())
			}
		}
	}
}

func TestAMemberWithoutTheShippedExtensionKeepsThePythonAnswer(t *testing.T) {
	legacy := 0
	app := frontend{stdout: io.Discard, stderr: io.Discard, getenv: func(string) string { return "" },
		isTeam: func() bool { return true }, lookupEnv: func(string) (string, bool) { return "", false },
		legacy:    func(string, []string) int { legacy++; return 2 },
		extension: func(*extensionCall) (int, bool) { return 0, false }}
	if code := app.run(t.Context(), []string{"nosuch", "x"}); code != 2 || legacy != 1 {
		t.Fatalf("unknown member extension returned %d after %d legacy calls", code, legacy)
	}
}

func TestForwardAgentExecutesNoninteractiveSudo(t *testing.T) {
	app := frontend{exec: func(path string, args, _ []string) int {
		want := []string{"-n", "/usr/bin/python3", "-I", "-B", "/kit/stack/tools/frostline_mount.py",
			"forward-run", "--device", "test", "--", "echo"}
		if path != "/usr/bin/sudo" || !slices.Equal(args, want) {
			t.Fatalf("forward exec %q %q", path, args)
		}
		return 27
	}}
	if code, handled := app.routeForward("/kit", []string{"forward", "agent", "--", "echo"}, "test"); !handled || code != 27 {
		t.Fatalf("forward result %d, handled %t", code, handled)
	}
}

func TestServiceUserHandoverPinsKit(t *testing.T) {
	t.Setenv("FROSTLINE_HOME", "/untrusted")
	app := frontend{isService: func() bool { return true }, exec: func(path string, args, env []string) int {
		if path != "/kit/bin/frostline" || !slices.Equal(args, []string{"ocr"}) ||
			!slices.Contains(env, "FROSTLINE_HOME=/kit") || slices.Contains(env, "FROSTLINE_HOME=/untrusted") {
			t.Fatalf("unexpected service handover to %q, args %q", path, args)
		}
		return 29
	}}
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"ocr"}, []string{"ocr"}, "", false); !handled || code != 29 {
		t.Fatalf("handover result %d, handled %t", code, handled)
	}
}

// The service user's scripts reach the core for the verbs only the core serves: the Python CLI has no route for them.
func TestServiceUserLookAndScreenshotAreNotHandedToPython(t *testing.T) {
	app := frontend{isService: func() bool { return true }, exec: func(path string, args, _ []string) int {
		t.Fatalf("a core verb was handed to %q %q", path, args)
		return 1
	}}
	for _, verb := range []string{"look", "screenshot"} {
		if _, handled := app.routeCaller(context.Background(), "/kit", []string{verb}, []string{verb}, "", false); handled {
			t.Fatalf("%s was handled before the core", verb)
		}
	}
}

// Root ruling r17e: `sudo -u frostline frostline up` and then `down` the same way take one route. While one of them was handed to the
// Python CLI it acted for sudo's account and the other for the service account, on two devices.
func TestServiceUserUpRelaunchAndDownAllReachTheCore(t *testing.T) {
	app := frontend{isService: func() bool { return true }, getenv: func(key string) string {
		return map[string]string{"SUDO_USER": "rowan"}[key]
	}, exec: func(path string, args, _ []string) int {
		t.Fatalf("a core verb was handed to %q %q", path, args)
		return 1
	}}
	for _, verb := range []string{"up", "relaunch", "down"} {
		if _, handled := app.routeCaller(context.Background(), "/kit", []string{verb}, []string{verb}, "", false); handled {
			t.Errorf("%s was handled before the core", verb)
		}
		if status, known := schema.CoreRoute(verb); !known || status != schema.RoutePublic {
			t.Errorf("%s is not the core's route: the front would hand it to the legacy caller (%v %v)", verb, status, known)
		}
	}
}

// A destination the caller cannot write is refused before anything is captured, in the words screenshot always used.
func TestScreenshotDestinationIsCheckedBeforeTheCapture(t *testing.T) {
	dir := t.TempDir()
	locked := filepath.Join(dir, "locked")
	if err := os.Mkdir(locked, 0o500); err != nil {
		t.Fatal(err)
	}
	existing := filepath.Join(dir, "old.png")
	if err := os.WriteFile(existing, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	cases := []struct{ path, kind, word string }{
		{dir, "usage", "is a directory"},
		{filepath.Join(dir, "missing", "a.png"), "usage", "is not an existing directory"},
		{"/dev/null", "usage", "is not a regular file"},
		{filepath.Join(existing, "a.png"), "usage", "invalid screenshot destination"},
		{filepath.Join(dir, "new.png"), "", ""},
		{existing, "", ""},
	}
	if os.Getuid() != 0 {
		cases = append(cases, struct{ path, kind, word string }{filepath.Join(locked, "a.png"), "permission", "cannot write screenshot"})
	}
	for _, tc := range cases {
		kind, message := screenshotDestination(tc.path)
		if kind != tc.kind || !strings.Contains(message, tc.word) {
			t.Errorf("%s: %q %q, want %q %q", tc.path, kind, message, tc.kind, tc.word)
		}
	}
}

func TestServeRefusesRootAndServiceUser(t *testing.T) {
	for _, caller := range []struct {
		uid     int
		service bool
	}{{uid: 0}, {uid: 1000, service: true}} {
		app := frontend{uid: func() int { return caller.uid }, isService: func() bool { return caller.service },
			exec: func(string, []string, []string) int {
				t.Fatal("disallowed caller reached serve execution")
				return 1
			}}
		if code, handled := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", true); !handled || code != 2 {
			t.Fatalf("serve result %d, handled %t", code, handled)
		}
	}
}

func TestUpdateExecUsesInstalledKitEnvironment(t *testing.T) {
	t.Setenv("FROSTLINE_HOME", "/untrusted")
	updater := filepath.Join(t.TempDir(), "frostline_update.py")
	if err := os.WriteFile(updater, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	args := []string{"update", "--list"}
	app := frontend{updater: updater, exec: func(path string, argv, env []string) int {
		if path != "/usr/bin/python3" || !slices.Equal(argv, []string{"-B", updater, "update", "--list"}) ||
			!slices.Contains(env, "FROSTLINE_HOME=/kit") || slices.Contains(env, "FROSTLINE_HOME=/untrusted") {
			t.Fatalf("incorrect update execution: path %q, argv %q", path, argv)
		}
		return 29
	}}
	if code, handled := app.routeCaller(context.Background(), "/kit", args, args, "", false); !handled || code != 29 {
		t.Fatalf("update result %d, handled %t", code, handled)
	}
}

func TestLaunchSecretsStayOutOfWireArgsAndEnv(t *testing.T) {
	const marker = "private-launch-value"
	args := []string{"up", "Demo", "--secret-arg", "fixture.token", "--secrets=-"}
	code, out := fakeDispatchWithInput(t, nil, args, strings.NewReader(`{"fixture":{"token":"`+marker+`"}}`), true,
		func(conn *wire.Conn, call *wire.Call) error {
			if call.Verb != "up" || call.LaunchSecrets["fixture.token"] != marker ||
				bytes.Contains(call.Args, []byte(marker)) || bytes.Contains(call.Args, []byte(`"secrets"`)) {
				return errors.New("invalid typed launch secret call")
			}
			for _, value := range call.Env {
				if strings.Contains(value, marker) {
					return errors.New("launch secret leaked to the call environment")
				}
			}
			return conn.Send(wire.Exit{Code: 0})
		})
	if code != 0 || strings.Contains(out, marker) {
		t.Fatal("launch failed or exposed the secret")
	}
}

// root decision 11-25: a member's up may opt in to the resident control socket, so the front must carry the switch.
func TestFrontKeepsTheControlSocketSwitchAndDropsOtherVariables(t *testing.T) {
	t.Setenv("FROSTLINE_STAGES", "1")
	t.Setenv("FROSTLINE_UNLISTED_SWITCH", "1")
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	got := callerio.KeptEnvironment(catalog.EnvKeep)
	if got["FROSTLINE_STAGES"] != "1" {
		t.Fatalf("the control socket switch did not cross the front: %v", got)
	}
	if _, kept := got["FROSTLINE_UNLISTED_SWITCH"]; kept {
		t.Fatal("a variable outside the keep list crossed the front")
	}
}

func TestSoloReachesTheCoreAsAWireField(t *testing.T) {
	code, _ := fakeDispatch(t, nil, []string{"--solo", "devices"}, func(conn *wire.Conn, call *wire.Call) error {
		if !call.Solo || call.Device != "" || call.Verb != "devices" || strings.Contains(string(call.Args), "solo") {
			return fmt.Errorf("call solo=%t device=%q args=%s", call.Solo, call.Device, call.Args)
		}
		return conn.Send(wire.Exit{Code: 0})
	})
	if code != 0 {
		t.Fatalf("--solo devices exit = %d", code)
	}
}

func TestSoloWithADeviceIsAUsageError(t *testing.T) {
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return false },
		legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
		client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
	if code := app.run(t.Context(), []string{"--solo", "--device", "d1", "devices"}); code != 2 || !strings.Contains(stderr.String(), "--solo") {
		t.Fatalf("exit %d, stderr %q", code, stderr.String())
	}
}

func TestSoloAfterTheSeparatorIsNotTaken(t *testing.T) {
	argv, solo := takeSolo([]string{"exec", "tool", "--solo"})
	if solo || len(argv) != 3 {
		t.Fatalf("exec tool argument taken: %v %t", argv, solo)
	}
	argv, solo = takeSolo([]string{"status", "--", "--solo"})
	if solo || len(argv) != 3 {
		t.Fatalf("argument after -- taken: %v %t", argv, solo)
	}
	argv, solo = takeSolo([]string{"status", "--solo"})
	if !solo || len(argv) != 1 {
		t.Fatalf("--solo not taken: %v %t", argv, solo)
	}
}

func TestLocaleIsForwardedOnlyAsAPlainName(t *testing.T) {
	keep := []string{"LANG", "LC_ALL", "LC_CTYPE"}
	cases := map[string]bool{
		"en_US.UTF-8": true, "C": true, "de_DE@euro": true, "C.UTF-8": true,
		"../../etc": false, "a b": false, "": false, "..@x": false, "@x": false, ".@x": false,
		"en_US.UTF-8\n": false, strings.Repeat("a", 64): true, strings.Repeat("a", 65): false,
	}
	for _, name := range keep {
		for value, forwarded := range cases {
			for _, other := range keep {
				t.Setenv(other, "")
			}
			t.Setenv(name, value)
			env := callerio.KeptEnvironment(keep)
			if got, ok := env[name]; ok != forwarded || (ok && got != value) {
				t.Errorf("%s=%q forwarded %t (%q), want %t", name, value, ok, got, forwarded)
			}
		}
	}
}

func TestSoloIsRefusedOnRoutesTheFrontServes(t *testing.T) {
	for _, argv := range [][]string{
		{"mcp"}, {"mcp", "call", "execute"}, {"forward", "agent"}, {"serve"}, {"version"},
	} {
		for _, placed := range [][]string{append([]string{"--solo"}, argv...), append(append([]string{}, argv...), "--solo")} {
			t.Run(strings.Join(placed, " "), func(t *testing.T) {
				var stdout, stderr bytes.Buffer
				app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
					lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return false },
					uid: func() int { return 1000 }, isService: func() bool { return false }, executable: "/bin/false",
					exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
					legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
					client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
				if code := app.run(t.Context(), placed); code != 2 || !strings.Contains(stderr.String(), "--solo is not supported") {
					t.Fatalf("exit %d, stderr %q", code, stderr.String())
				}
			})
		}
	}
}

// The ssh client that came before the Go laptop front asks for a look with `look /tmp/frostline-look.XXXX/screen.png --json`
// (a `--device` before the verb or not). Its answer must say to install the current client and how, not "unrecognized
// arguments". Its other shape, `look --inline-png`, is still a flag of look, and a person's own `look out.png` keeps the
// screenshot hint.
func TestOlderClientLookIsToldToInstallTheLaptopClient(t *testing.T) {
	newApp := func(stdout, stderr *bytes.Buffer) frontend {
		return frontend{stdout: stdout, stderr: stderr, getenv: func(string) string { return "" },
			lookupEnv: func(string) (string, bool) { return "", false }, isTeam: func() bool { return true },
			isService: func() bool { return false }, uid: func() int { return 1000 },
			exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
			legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
			client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
	}
	account := refusal.Account() // the caller's own account, or NAME for root
	if account == "" {
		account = "NAME"
	}
	reply := func(t *testing.T, line string) (int, struct{ Kind, Message, Next string }) {
		t.Helper()
		var stdout, stderr bytes.Buffer
		app := newApp(&stdout, &stderr)
		status := app.run(t.Context(), strings.Fields(line))
		var out struct{ Kind, Message, Next string }
		var raw struct {
			Kind    string `json:"error"`
			Message string `json:"message"`
			Next    string `json:"next"`
		}
		_ = json.Unmarshal(stdout.Bytes(), &raw)
		out.Kind, out.Message, out.Next = raw.Kind, raw.Message, raw.Next
		return status, out
	}
	for _, line := range []string{
		"look /tmp/frostline-look.Ab3dEf9x/screen.png --json",
		"--device alice-phone look /tmp/frostline-look.Ab3dEf9x/screen.png --json",
		"look /tmp/frostline-look.Ab3dEf9x/screen.png --json --labels 5 --scale 2",
	} {
		status, got := reply(t, line)
		if status != 2 || got.Kind != "usage" || !strings.Contains(got.Message, "this frostline client is older than the box: install the current laptop client") ||
			!strings.Contains(got.Message, "`sudo frostline team invite "+account+"`") || !strings.Contains(got.Next, "sudo frostline team invite "+account) ||
			strings.Contains(got.Message, "unrecognized") {
			t.Fatalf("%s: status %d, %+v", line, status, got)
		}
	}
	for _, line := range []string{"look out.png --json", "look /tmp/other/screen.png --json", "look /tmp/frostline-look.x/other.png --json"} {
		if _, got := reply(t, line); strings.Contains(got.Message, "older than the box") || !strings.Contains(got.Message, "look no longer saves a file") {
			t.Fatalf("%s: %+v", line, got)
		}
	}
}

// The service user's front is a take's step: it never looks at a file itself (it would see every path of the box), so a wait for
// a file reaches the core, which confines a member to their own devices.
func TestAWaitForAFileIsLookedAtByThePersonNeverByTheServiceUser(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	path := filepath.Join(dir, "there")
	if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, service := range []bool{false, true} {
		var out bytes.Buffer
		app := frontend{stdout: &out, stderr: io.Discard, getenv: func(string) string { return "" }, isService: func() bool { return service },
			lookupEnv: func(string) (string, bool) { return "", false }}
		code, handled := app.routeCaller(t.Context(), "/kit", []string{"wait", "--for", "file", path, "--json"}, []string{"wait", "--for", "file", path, "--json"}, "", true)
		if service {
			if strings.Contains(out.String(), `"for":"file"`) {
				t.Fatalf("the service user's front looked at the file: %d %t %s", code, handled, out.String())
			}
			continue
		}
		if code != 0 || !handled || !strings.Contains(out.String(), `"ok":true`) {
			t.Fatalf("the person's front did not look at their file: %d %t %s", code, handled, out.String())
		}
	}
}
