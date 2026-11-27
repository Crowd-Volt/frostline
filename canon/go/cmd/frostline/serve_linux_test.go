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

// serve and the box form `token` run the Go process on every box: there is no Python serve and no switch. Root and the
// service user are refused.
func TestServeRunsTheGoProcess(t *testing.T) {
	var got *serve.Options
	app, _, _, python := serveApp(t, nil, 1000, false)
	app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
	argv := []string{"serve", "--listen", "127.0.0.1:7411"}
	if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 0 || len(*python) != 0 || got == nil {
		t.Fatalf("code %d handled %t python %v", code, handled, *python)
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
			app, _, _, _ = serveApp(t, nil, caller.uid, caller.service)
			app.serveRun = func(context.Context, *serve.Options) error { t.Fatal("a refused caller started serve"); return nil }
			if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 2 {
				t.Fatalf("%v as %+v: code %d handled %t", argv, caller, code, handled)
			}
		}
	}
}

func TestServeOptionsAreChecked(t *testing.T) {
	for name, c := range map[string]struct {
		want string
		argv []string
	}{
		"unknown option": {"Unknown option", []string{"serve", "--tls-off"}},
		"all interfaces": {"--i-understand-public", []string{"serve", "--listen", "0.0.0.0:7400"}},
		"a host name":    {"not a host name", []string{"serve", "--listen=box:7400"}},
	} {
		app, _, errs, _ := serveApp(t, nil, 1000, false)
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatalf("%s: serve started", name); return nil }
		if code, _ := app.routeCaller(context.Background(), "/kit", c.argv, c.argv, "", false); code != 2 || !strings.Contains(errs.String(), c.want) {
			t.Errorf("%s: code %d stderr %q", name, code, errs.String())
		}
	}
	app, _, errs, _ := serveApp(t, nil, 1000, false)
	app.serveRun = func(context.Context, *serve.Options) error { return os.ErrPermission }
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve", "--listen", "127.0.0.1:7400"}, []string{"serve", "--listen", "127.0.0.1:7400"}, "", false); code != 1 ||
		!strings.Contains(errs.String(), "Permission denied") {
		t.Fatalf("a failed serve: code %d stderr %q", code, errs.String())
	}
}

// The token verbs run on the box through the front: the member's own store under the member's own home.
func TestTokenVerbsThroughTheFront(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000, false)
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

// `frostline token` is the front's own verb even for a team member: it must not be taken for an extension and handed to the
// legacy caller (the lab 5 replay: "no verb 'token'").
func TestTokenIsNotAnExtensionForATeamMember(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000, false)
	app.isTeam = func() bool { return true }
	app.legacy = func(string, []string) int { t.Fatal("token went to the legacy caller"); return 1 }
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "ls"}); code != 0 || !strings.Contains(out.String(), "[]") {
		t.Fatalf("code %d out %q", code, out.String())
	}
}

// `token create --device D` pins the token: the front's own --device is not the pin, so the verb still gets the word.
func TestTokenCreateKeepsItsDevicePin(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000, false)
	app.isTeam = func() bool { return true }
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "create", "--name", "pinned", "--scope", "drive", "--device", "d1"}); code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create: %d %q", code, out.String())
	}
	home, _ := app.home()
	store, err := os.ReadFile(filepath.Join(home, ".config", "frostline", "serve", "tokens.json")) // #nosec G304 -- the test's own store
	if err != nil || !strings.Contains(string(store), `"d1"`) {
		t.Fatalf("the token is not pinned: %v %s", err, store)
	}
}
