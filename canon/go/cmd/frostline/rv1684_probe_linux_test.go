package main

// REVIEW-1684 probes. Copy into canon/go/cmd/frostline/. Each test FAILS on 3587283d5 and should pass once its finding is
// fixed.

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/serve"
)

// Finding 3: forward changes from a gated origin are refused ("require a direct shell as your Unix account"), but minting
// an admin bearer token is not. A key whose authorized_keys line forces `frostline ...` (SSH_ORIGINAL_COMMAND) can mint an
// admin token for the member's serve and so leave the forced command's limits behind.
func TestRV1684GatedOriginCannotMintTokens(t *testing.T) {
	for _, origin := range []string{"SSH_ORIGINAL_COMMAND", "FROSTLINE_MCP_CHILD", "FROSTLINE_RUN_ID"} {
		env := map[string]string{origin: "x"}
		app, out, _, _ := serveApp(t, env, 1000, false)
		app.portsOwner = myUID()
		app.lookupEnv = func(k string) (string, bool) { v, ok := env[k]; return v, ok }
		argv := []string{"token", "create", "--name", "ci", "--scope", "admin"}
		code, _ := app.routeCaller(context.Background(), "/kit", argv, argv, "", false)
		if code == 0 || strings.HasPrefix(out.String(), "flt_") {
			t.Errorf("origin %s minted an admin token (code %d)", origin, code)
		}
	}
}

// implFile writes a root-owned admin file (the ports map) owned by the test's own account (the production owner is root).
func implFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "setting")
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil { //nolint:gosec // a test setting
		t.Fatal(err)
	}
	return path
}

// A gated origin may look (token ls) but not start a serve or change a token, in both spellings.
func TestGatedOriginMayOnlyListTokens(t *testing.T) {
	for _, argv := range [][]string{{"serve"}, {"token", "create", "--name", "x", "--scope", "drive"}, {"serve", "token", "revoke", "x"}, {"token", "revoke", "x"}} {
		app, _, _, _ := serveApp(t, map[string]string{"FROSTLINE_MCP_CHILD": "1"}, 1000, false)
		app.portsOwner = myUID()
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatal("a gated origin started serve"); return nil }
		if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code == 0 {
			t.Errorf("%v: code %d handled %t", argv, code, handled)
		}
	}
	app, out, _, _ := serveApp(t, map[string]string{"FROSTLINE_MCP_CHILD": "1"}, 1000, false)
	app.portsOwner = myUID()
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"token", "ls"}, []string{"token", "ls"}, "", false); !handled || code != 0 {
		t.Fatalf("token ls from a gated origin: %d %t %s", code, handled, out)
	}
}

// A team box starts serve on the member's assigned port only: with no entry it refuses to start, with one it listens there.
func TestServeTeamPortComesFromTheAdminMap(t *testing.T) {
	ports := implFile(t, `{"alice":7403}`)
	app, _, errs, _ := serveApp(t, nil, 1000, false)
	app.portsOwner = myUID()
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
