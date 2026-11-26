package main

// REVIEW-1684 probes. Copy into canon/go/cmd/frostline/. Each test FAILS on 3587283d5 and should pass once its finding is
// fixed.

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/cli/serve"
)

// Finding 2: the switch is read from the caller's environment, and the unit sets it only for the serve process. A member
// whose Go serve runs from frostline-serve@NAME types `frostline serve token revoke laptop` in an ordinary shell: the
// front sends it to frostline_serve.py, which edits the Python store. The token stays valid on the Go serve, and the
// member was told it was revoked (or got a Python "no such token").
func TestRV1684RevokeReachesTheStoreTheRunningServeReads(t *testing.T) {
	setting := implFile(t, "go\n")
	app, _, _, _ := serveApp(t, nil, 1000, false)
	app.serveImplFile, app.serveImplOwner = setting, myUID()
	create := []string{"token", "create", "--name", "laptop", "--scope", "admin"}
	if code, handled := app.routeCaller(context.Background(), "/kit", create, create, "", false); !handled || code != 0 {
		t.Fatalf("create: %d %t", code, handled)
	}
	home, _ := app.home()

	off, _, _, python := serveApp(t, nil, 1000, false) // the member's shell: no FROSTLINE_SERVE_IMPL, the same box setting
	off.home = app.home
	off.serveImplFile, off.serveImplOwner = setting, myUID()
	revoke := []string{"serve", "token", "revoke", "laptop"}
	code, _ := off.routeCaller(context.Background(), "/kit", revoke, revoke, "", false)

	list, err := serve.NewTokens(filepath.Join(home, ".config", "frostline", "serve"), time.Now).List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	live := slices.ContainsFunc(list, func(i serve.TokenInfo) bool { return i.Name == https.TokenName("laptop") })
	if live && (len(*python) > 0 || code == 0) {
		t.Fatalf("revoke without the switch went to %v (code %d) and the Go store still holds the token", *python, code)
	}
}

// Finding 3: forward changes from a gated origin are refused ("require a direct shell as your Unix account"), but minting
// an admin bearer token is not. A key whose authorized_keys line forces `frostline ...` (SSH_ORIGINAL_COMMAND) can mint an
// admin token for the member's serve and so leave the forced command's limits behind. Once S3h makes Go the default this
// needs no environment at all.
func TestRV1684GatedOriginCannotMintTokens(t *testing.T) {
	for _, origin := range []string{"SSH_ORIGINAL_COMMAND", "FROSTLINE_MCP_CHILD", "FROSTLINE_RUN_ID"} {
		env := map[string]string{origin: "x"}
		app, out, _, _ := serveApp(t, env, 1000, false)
		app.serveImplFile, app.serveImplOwner = implFile(t, "go"), myUID()
		app.lookupEnv = func(k string) (string, bool) { v, ok := env[k]; return v, ok }
		argv := []string{"token", "create", "--name", "ci", "--scope", "admin"}
		code, _ := app.routeCaller(context.Background(), "/kit", argv, argv, "", false)
		if code == 0 || strings.HasPrefix(out.String(), "flt_") {
			t.Errorf("origin %s minted an admin token (code %d)", origin, code)
		}
	}
}

// implFile writes an admin setting owned by the test's own account (the production owner is root).
func implFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "serve-impl")
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil { //nolint:gosec // a test setting
		t.Fatal(err)
	}
	return path
}

// The setting file decides, and the environment is ignored once it exists: a member cannot flip their shell to the other
// store (or the unit's serve to the other implementation) by setting a variable.
func TestServeImplFileOverridesTheEnvironment(t *testing.T) {
	for _, tc := range []struct {
		file, env string
		goServe   bool
	}{{"go", "", true}, {"go", "python", true}, {"python", "go", false}, {"python\n", "", false}} {
		app, _, _, _ := serveApp(t, map[string]string{serveImplEnv: tc.env}, 1000, false)
		app.serveImplFile, app.serveImplOwner = implFile(t, tc.file), myUID()
		if got, err := app.serveImplementation(); err != nil || got != tc.goServe {
			t.Errorf("file %q env %q: %v %v", tc.file, tc.env, got, err)
		}
	}
	app, _, _, _ := serveApp(t, map[string]string{serveImplEnv: "go"}, 1000, false)
	app.serveImplFile = filepath.Join(t.TempDir(), "absent")
	if got, err := app.serveImplementation(); err != nil || !got {
		t.Fatalf("no file: the test override applies: %v %v", got, err)
	}
}

// A setting that is not root's, is writable by others, is a link, or says something else is an error, and serve and token
// refuse rather than pick a store.
func TestServeImplFileMustBeTrusted(t *testing.T) {
	app, out, errs, python := serveApp(t, map[string]string{serveImplEnv: "go"}, 1000, false)
	app.serveImplOwner = myUID()
	other := app.serveImplOwner + 1
	for name, setup := range map[string]func() string{
		"not root's": func() string { app.serveImplOwner = other; return implFile(t, "go") },
		"group writable": func() string {
			app.serveImplOwner = myUID()
			p := implFile(t, "go")
			_ = os.Chmod(p, 0o664) //nolint:gosec // a test setting that others may write
			return p
		},
		"garbage": func() string { app.serveImplOwner = myUID(); return implFile(t, "yes") },
		"a link": func() string {
			app.serveImplOwner = myUID()
			p := filepath.Join(t.TempDir(), "link")
			_ = os.Symlink(implFile(t, "go"), p)
			return p
		},
	} {
		app.serveImplFile = setup()
		for _, argv := range [][]string{{"serve"}, {"token", "ls"}, {"serve", "token", "ls"}} {
			out.Reset()
			errs.Reset()
			code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false)
			if !handled || code == 0 || len(*python) != 0 {
				t.Errorf("%s %v: code %d handled %t python %v", name, argv, code, handled, *python)
			}
		}
	}
}

// A gated origin may look (token ls) but not start a serve or change a token, in both spellings.
func TestGatedOriginMayOnlyListTokens(t *testing.T) {
	for _, argv := range [][]string{{"serve"}, {"token", "create", "--name", "x", "--scope", "drive"}, {"serve", "token", "revoke", "x"}, {"token", "revoke", "x"}} {
		app, _, _, _ := serveApp(t, map[string]string{"FROSTLINE_MCP_CHILD": "1"}, 1000, false)
		app.serveImplFile, app.serveImplOwner = implFile(t, "go"), myUID()
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatal("a gated origin started serve"); return nil }
		if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code == 0 {
			t.Errorf("%v: code %d handled %t", argv, code, handled)
		}
	}
	app, out, _, _ := serveApp(t, map[string]string{"FROSTLINE_MCP_CHILD": "1"}, 1000, false)
	app.serveImplFile, app.serveImplOwner = implFile(t, "go"), myUID()
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"token", "ls"}, []string{"token", "ls"}, "", false); !handled || code != 0 {
		t.Fatalf("token ls from a gated origin: %d %t %s", code, handled, out)
	}
}

// A team box starts serve on the member's assigned port only: with no entry it refuses to start, with one it listens there.
func TestServeTeamPortComesFromTheAdminMap(t *testing.T) {
	ports := implFile(t, `{"alice":7403}`)
	app, _, errs, _ := serveApp(t, nil, 1000, false)
	app.serveImplFile, app.serveImplOwner = implFile(t, "go"), myUID()
	app.servePortsFile = ports
	app.isTeam = func() bool { return true }
	var got *serve.Options
	app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
	app.account = func(int) (string, error) { return "mallory", nil }
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", false); !handled || code == 0 || got != nil {
		t.Fatalf("no entry: code %d handled %t ran %t (%s)", code, handled, got != nil, errs)
	}
	app.account = func(int) (string, error) { return "alice", nil }
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", false); !handled || code != 0 || got == nil || got.Listen.Addr.Port() != 7403 {
		t.Fatalf("alice: code %d handled %t %+v", code, handled, got)
	}
	got = nil
	argv := []string{"serve", "--listen", "127.0.0.1:7404"}
	if code, _ := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); code == 0 || got != nil {
		t.Fatalf("another member's port was taken: code %d", code)
	}
}

func myUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a uid

// REVIEW-1684b A2: the origin gate holds on the Python store too, which is the default until the cutover: a forced-command
// key, an MCP child or a Code Mode child cannot start serve or change a token there, and may still list tokens.
func TestGatedOriginIsRefusedOnThePythonStoreToo(t *testing.T) {
	for _, origin := range []string{"FROSTLINE_MCP_CHILD", "FROSTLINE_RUN_ID", "SSH_ORIGINAL_COMMAND"} {
		for _, argv := range [][]string{{"serve"}, {"serve", "token", "create", "--name", "x", "--scope", "admin"}, {"serve", "token", "revoke", "x"}} {
			app, _, _, python := serveApp(t, map[string]string{origin: "1"}, 1000, false)
			app.serveImplFile, app.serveImplOwner = implFile(t, "python"), myUID()
			if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code == 0 || len(*python) != 0 {
				t.Errorf("%s %v: code %d handled %t python %v", origin, argv, code, handled, *python)
			}
		}
		app, _, _, python := serveApp(t, map[string]string{origin: "1"}, 1000, false)
		app.serveImplFile, app.serveImplOwner = implFile(t, "python"), myUID()
		argv := []string{"serve", "token", "ls"}
		if _, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || len(*python) == 0 {
			t.Errorf("%s: token ls was not left to the Python store", origin)
		}
	}
}
