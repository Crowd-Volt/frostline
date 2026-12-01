//go:build linux

package main

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/cli/serve"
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
	store := storedTokens(t, home)
	if strings.Contains(store, `"lap1"`) {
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
	store := storedTokens(t, home)
	if !strings.Contains(store, `"d1"`) || !strings.Contains(store, `"d2"`) {
		t.Fatalf("both pins: %s", store)
	}
}

// storedTokens is the member's token store as `token ls` shows it.
func storedTokens(t *testing.T, home string) string {
	t.Helper()
	store := serve.NewTokens(serve.DefaultDirs(home).Config, time.Now, sqlite.OpenServeTokens)
	defer func() { _ = store.Close() }()
	list, err := store.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	b, err := json.Marshal(list)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}
