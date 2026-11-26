package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/serve"
)

func serveApp(t *testing.T, env map[string]string, uid int, service bool) (*frontend, *bytes.Buffer, *bytes.Buffer, *[]string) {
	t.Helper()
	var out, errs bytes.Buffer
	var pythonArgs []string
	home := t.TempDir()
	app := &frontend{stdout: &out, stderr: &errs, uid: func() int { return uid }, isService: func() bool { return service },
		getenv: func(k string) string { return env[k] }, home: func() (string, error) { return home, nil },
		exec: func(path string, argv, _ []string) int { pythonArgs = append([]string{path}, argv...); return 7 }}
	app.client.Socket = "/run/test/core.sock"
	return app, &out, &errs, &pythonArgs
}

// Python's serve stays the default until the switch is set; the switch sends serve, and the box form `token`, to the Go
// process; root and the service user are refused either way.
func TestServeSwitch(t *testing.T) {
	app, _, _, python := serveApp(t, nil, 1000, false)
	app.serveRun = func(context.Context, *serve.Options) error {
		t.Fatal("the Go serve ran without the switch")
		return nil
	}
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", false); !handled || code != 7 || len(*python) == 0 ||
		!strings.HasSuffix((*python)[len(*python)-1], "frostline_serve.py") && (*python)[len(*python)-1] != "serve" {
		t.Fatalf("default: code %d handled %t python %v", code, handled, *python)
	}
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"token", "ls"}, []string{"token", "ls"}, "", false); handled || code != 0 {
		t.Fatalf("token without the switch was taken: %d %t", code, handled)
	}

	env := map[string]string{serveImplEnv: "go"}
	var got *serve.Options
	app, _, _, python = serveApp(t, env, 1000, false)
	app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
	argv := []string{"serve", "--listen", "127.0.0.1:7411"}
	if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 0 || len(*python) != 0 || got == nil {
		t.Fatalf("switch on: code %d handled %t python %v", code, handled, *python)
	}
	home, _ := app.home()
	if got.Kit != "/kit" || got.CoreSocket != "/run/test/core.sock" || got.Listen.Addr.String() != "127.0.0.1:7411" || got.Listen.Exposed ||
		got.Dirs != serve.DefaultDirs(home) {
		t.Fatalf("options %+v", got)
	}

	for _, caller := range []struct {
		uid     int
		service bool
	}{{0, false}, {1000, true}} {
		for _, argv := range [][]string{{"serve"}, {"serve", "token", "ls"}, {"token", "ls"}} {
			app, _, _, _ = serveApp(t, env, caller.uid, caller.service)
			app.serveRun = func(context.Context, *serve.Options) error { t.Fatal("a refused caller started serve"); return nil }
			if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 2 {
				t.Fatalf("%v as %+v: code %d handled %t", argv, caller, code, handled)
			}
		}
	}
}

func TestServeOptionsAreChecked(t *testing.T) {
	env := map[string]string{serveImplEnv: "go"}
	for name, c := range map[string]struct {
		want string
		argv []string
	}{
		"agent device removed": {"removed", []string{"serve", "--agent-device"}},
		"unknown option":       {"Unknown option", []string{"serve", "--tls-off"}},
		"all interfaces":       {"--i-understand-public", []string{"serve", "--listen", "0.0.0.0:7400"}},
		"a host name":          {"not a host name", []string{"serve", "--listen=box:7400"}},
	} {
		app, _, errs, _ := serveApp(t, env, 1000, false)
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatalf("%s: serve started", name); return nil }
		if code, _ := app.routeCaller(context.Background(), "/kit", c.argv, c.argv, "", false); code != 2 || !strings.Contains(errs.String(), c.want) {
			t.Errorf("%s: code %d stderr %q", name, code, errs.String())
		}
	}
	app, _, errs, _ := serveApp(t, env, 1000, false)
	app.serveRun = func(context.Context, *serve.Options) error { return os.ErrPermission }
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve", "--listen", "127.0.0.1:7400"}, []string{"serve", "--listen", "127.0.0.1:7400"}, "", false); code != 1 ||
		!strings.Contains(errs.String(), "Permission denied") {
		t.Fatalf("a failed serve: code %d stderr %q", code, errs.String())
	}
}

// The token verbs run on the box through the front: the member's own store under the member's own home.
func TestTokenVerbsThroughTheFront(t *testing.T) {
	env := map[string]string{serveImplEnv: "go"}
	app, out, _, _ := serveApp(t, env, 1000, false)
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"token", "create", "--name", "a", "--scope", "drive"},
		[]string{"token", "create", "--name", "a", "--scope", "drive"}, "", false); !handled || code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create: %d %t %q", code, handled, out.String())
	}
	home, _ := app.home()
	if _, err := os.Stat(filepath.Join(home, ".config", "frostline", "serve", "tokens.json")); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve", "token", "ls"}, []string{"serve", "token", "ls"}, "", false); code != 0 || !strings.Contains(out.String(), `"name": "a"`) {
		t.Fatalf("serve token ls: %d %q", code, out.String())
	}
}
