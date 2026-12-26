package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
)

// `frostline logs` in JSON has what Metro was told, without --js and with it; another log of the device passes as the core gave it.
func TestLogsHaveWhatMetroWasTold(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), testHang)
	defer cancel()
	home, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // Short Unix socket path on CI.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(home) }()
	for _, name := range []string{"XDG_STATE_HOME", "FROSTLINE_CONTEXT", "FROSTLINE_HOST"} {
		t.Setenv(name, "")
	}
	log := filepath.Join(home, "metro.log")
	if err = os.WriteFile(log, []byte("iOS Bundled 8ms index.ts (1 module)\n ERROR  [TypeError: x] \n\nCall Stack\n  go (src/a.ts:4:2)\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte(":d1"))
	session := filepath.Join(home, ".local", "state", "frostline", "rn", hex.EncodeToString(sum[:])[:12])
	if err = os.MkdirAll(session, 0o700); err != nil {
		t.Fatal(err)
	}
	control, err := listenTestSocket(ctx, filepath.Join(session, "control"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = control.Close() }()
	go func() {
		for conn, aerr := control.Accept(); aerr == nil; conn, aerr = control.Accept() {
			_, _ = bufio.NewReader(conn).ReadString('\n')
			_, _ = conn.Write([]byte(`{"ok":true,"metro_log":"` + log + "\"}\n"))
			_ = conn.Close()
		}
	}()
	path := filepath.Join(home, "core.sock")
	core, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = core.Close() }()
	const answer = `{"ok":true,"lines":[]}` + "\n"
	for option, told := range map[string]bool{"": true, "--js": true, "--source=js": true, "--native": false} {
		received := make(chan error, 1)
		go func() {
			received <- serveTestCall(core, func(conn *wire.Conn, _ *wire.Call) error {
				if serr := conn.Send(wire.Out{B64: []byte(answer)}); serr != nil {
					return serr
				}
				return conn.Send(wire.Exit{})
			})
		}()
		var stdout, stderr bytes.Buffer
		app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" }, home: func() (string, error) { return home, nil },
			lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: path}}
		code := app.run(ctx, strings.Fields("--device d1 logs --json "+option))
		if serr := <-received; serr != nil || code != 0 {
			t.Fatalf("%s: code %d, %v: %s", option, code, serr, stderr.String())
		}
		if got := stdout.String(); strings.Contains(got, `"js_error":{"message":"TypeError: x","at":"src/a.ts:4"}`) != told || !told && got != answer {
			t.Errorf("logs %s: %s", option, got)
		}
	}
}
