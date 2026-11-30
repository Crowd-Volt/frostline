package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
)

// canary 11-29 (release-tooling r3): a service-side child runs the installed front in a member's home, which the service
// user cannot search; os.Getwd failed with "stat .: permission denied" and the call (open-url's down of the Safari session)
// ended without reaching the core. The front now calls from "/" then.
func TestAnUnsearchableWorkingDirectoryStillReachesTheCore(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root searches every directory")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // Short Unix socket path on CI.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	locked := filepath.Join(dir, "home")
	if err = os.Mkdir(locked, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Chdir(locked)
	if err = os.Chmod(locked, 0); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.Chmod(locked, 0o700) }() //nolint:gosec // restore for RemoveAll
	if _, err = os.Getwd(); err == nil {
		t.Skip("this system resolves an unsearchable working directory")
	}
	path := filepath.Join(dir, "core.sock")
	listener, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	received := make(chan error, 1)
	go func() {
		received <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			if call.Cwd != "/" {
				return errors.New("cwd " + call.Cwd)
			}
			if err := conn.Send(wire.Out{B64: []byte("{\"ok\":true}\n")}); err != nil {
				return err
			}
			return conn.Send(wire.Exit{Code: 0})
		})
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: path}}
	if code := app.run(ctx, []string{"devices", "--json"}); code != 0 {
		t.Fatalf("code %d, stderr %s", code, stderr.String())
	}
	if serverErr := <-received; serverErr != nil {
		t.Fatal(serverErr)
	}
}
