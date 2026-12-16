package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/coderun"
	"frostline/cli/local"
)

// An inner call runs in `frostline mcp`'s own process: a route that would replace the process (update's Python, a refreshed
// front) fails the call instead.
func TestAnInnerCallNeverReplacesTheProcess(t *testing.T) {
	updater := filepath.Join(t.TempDir(), "frostline_update.py")
	if err := os.WriteFile(updater, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	app := frontend{updater: updater, exec: func(string, []string, []string) int { t.Error("an inner call reached exec"); return 0 },
		legacy: func(string, []string) int { t.Error("an inner call reached legacy"); return 0 }}
	var out bytes.Buffer
	if code := app.inner(t.Context(), []string{"update", "--list"}, nil, nil, &out); code != 126 {
		t.Fatalf("inner update exited %d, want 126", code)
	}
	if coderun.NoExec("/usr/bin/python3", nil, nil) != 126 {
		t.Fatal("NoExec ran")
	}
}

// A refusal of an inner call is written on the call's own streams, never on the process's stdout (the MCP transport).
func TestAnInnerCallsRefusalIsWrittenOnTheCallsStdout(t *testing.T) {
	app := frontend{uid: func() int { return 0 }, exec: func(string, []string, []string) int { t.Error("root reached serve"); return 0 }}
	var out bytes.Buffer
	if code := app.inner(t.Context(), []string{"serve", "--json"}, nil, nil, &out); code != 2 {
		t.Fatalf("inner serve exited %d, want 2", code)
	}
	if !strings.Contains(out.String(), "serve runs as your own account") {
		t.Fatalf("the refusal was not on the call's stdout: %q", out.String())
	}
}

// An inner call carries the run's environment to the core, not `frostline mcp`'s.
func TestAnInnerCallCarriesTheRunsEnvironment(t *testing.T) {
	t.Setenv("FROSTLINE_STAGES", "")
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	path := filepath.Join(dir, "core.sock")
	listener, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	done := make(chan error, 1)
	go func() {
		done <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			if call.Env["FROSTLINE_STAGES"] != "run" {
				return errors.New("the inner call carried this process's environment: " + call.Env["FROSTLINE_STAGES"])
			}
			return conn.Send(wire.Exit{Code: 0})
		})
	}()
	app := frontend{client: local.Client{Socket: path}, legacy: func(string, []string) int { t.Error("legacy"); return 0 }}
	var out bytes.Buffer
	code := app.inner(ctx, []string{"device", "list", "--json"}, []string{"FROSTLINE_STAGES=run"}, nil, &out)
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-ctx.Done():
		t.Fatalf("the inner call never reached the core: exit %d, %s", code, out.String())
	}
	if code != 0 {
		t.Fatalf("inner call exited %d: %s", code, out.String())
	}
}
