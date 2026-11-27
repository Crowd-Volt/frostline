//go:build linux

package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// REVIEW-1712b S4: the pin fix appends the front's device, and that device falls back to FROSTLINE_DEVICE
// (takeDevice). A member who exports FROSTLINE_DEVICE (the refusal text tells them to) and runs
// `frostline token create --name ci --scope admin` without --device gets a token pinned to that device, with admin dropped,
// and nothing says so.
func TestTokenCreateIgnoresTheEnvironmentDevice(t *testing.T) {
	app, out, errs, _ := serveApp(t, map[string]string{"FROSTLINE_DEVICE": "lap1"}, 1000, false)
	app.isTeam = func() bool { return true }
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "create", "--name", "wide", "--scope", "drive"}); code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create without --device, FROSTLINE_DEVICE=lap1: %d %q %q", code, out.String(), errs.String())
	}
	home, _ := app.home()
	store, err := os.ReadFile(filepath.Join(home, ".config", "frostline", "serve", "tokens.json")) // #nosec G304 -- the test's own store
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(store), `"lap1"`) {
		t.Errorf("a token created without --device was pinned to FROSTLINE_DEVICE: %s", store)
	}
}

// Two pins arrive as two pins: the front takes the first --device, the verb reads the second, and the fix puts the first back.
func TestTokenCreateKeepsTwoPins(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000, false)
	app.isTeam = func() bool { return true }
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "create", "--name", "two", "--scope", "drive", "--device", "d1", "--device", "d2"}); code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create: %d %q", code, out.String())
	}
	home, _ := app.home()
	store, err := os.ReadFile(filepath.Join(home, ".config", "frostline", "serve", "tokens.json")) // #nosec G304 -- the test's own store
	if err != nil || !strings.Contains(string(store), `"d1"`) || !strings.Contains(string(store), `"d2"`) {
		t.Fatalf("both pins: %v %s", err, store)
	}
}
