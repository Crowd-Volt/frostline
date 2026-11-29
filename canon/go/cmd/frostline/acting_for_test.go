package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
)

// sentCall runs argv through a front that runs as the service user (or not) with env, against a core that answers every call
// and keeps the first it was sent.
func sentCall(t *testing.T, service bool, env map[string]string, argv []string) wire.Call {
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
	var got wire.Call
	done := make(chan error, 1)
	go func() {
		done <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			got = *call
			return conn.Send(wire.Exit{Code: 0})
		})
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{legacy: func(string, []string) int { t.Error("unexpected legacy fallback"); return 125 }, stdout: &stdout, stderr: &stderr,
		getenv:    func(key string) string { return env[key] },
		isService: func() bool { return service }, isTeam: func() bool { return true },
		lookupEnv: func(key string) (string, bool) { v, ok := env[key]; return v, ok }, client: local.Client{Socket: path}}
	if code := app.run(ctx, argv); code != 0 {
		t.Fatalf("%v exit %d: %s", argv, code, stderr.String())
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	return got
}

// REVIEW-1799b P1: the service-side CLI calls the core through this front for the member it serves. Its environment says who
// (SUDO_USER, written by sudo or by the core), and the call names that account, so the core decides it as theirs.
func TestAFrontRunAsTheServiceNamesTheAccountItServes(t *testing.T) {
	for name, tc := range map[string]struct {
		env     map[string]string
		want    string
		service bool
	}{
		"the service-side CLI of a member": {map[string]string{"SUDO_USER": "alice"}, "alice", true},
		"the service-side CLI of an admin": {map[string]string{"SUDO_USER": "carol"}, "carol", true},
		"a kit job names nobody":           {map[string]string{}, "", true},
		"a member's own front":             {map[string]string{"SUDO_USER": "alice"}, "", false},
		"root's own front":                 {map[string]string{"SUDO_USER": "carol"}, "", false},
	} {
		t.Run(name, func(t *testing.T) {
			if got := sentCall(t, tc.service, tc.env, []string{"devices"}); got.ActingFor != tc.want {
				t.Fatalf("acting_for = %q, want %q", got.ActingFor, tc.want)
			}
		})
	}
}
