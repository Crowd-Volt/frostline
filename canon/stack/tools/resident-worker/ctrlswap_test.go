package main

import (
	"os"
	"path/filepath"
	"testing"
)

// replaceApp is what `frostline relaunch` leaves when DisplayHost replaces the app alone: display.c moves the old app's text
// files away, launcher.c says so in app-only.done, and the command unlinks the text and context counters. The frames
// directory, its archives and the generation stay.
func replaceApp(t *testing.T, f *fixture) {
	t.Helper()
	old := filepath.Join(f.frames, "app-only.1")
	if err := os.Mkdir(old, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, kind := range []string{"frostline-text-cmd-*", "frostline-text-result-*"} {
		names, _ := filepath.Glob(filepath.Join(f.frames, kind))
		for _, n := range names {
			_ = os.Rename(n, filepath.Join(old, filepath.Base(n)))
		}
	}
	if err := os.WriteFile(filepath.Join(f.frames, "app-only.done"), []byte(`{"cycle":1,"old":10,"new":11,"replace_us":9}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []string{"text", "context"} {
		_ = os.Remove(f.dev.counterPath(c))
	}
}

func tapFor(t *testing.T, f *fixture, call int, id map[string]any) map[string]any {
	t.Helper()
	return callV2(t, f, call, "tap", map[string]any{"x": 10, "y": 10, "hold_ms": 0, "rid": "tap-1", "epoch": id["epoch"], "generation": id["generation"]})
}

func identityOf(t *testing.T, f *fixture, call int) map[string]any {
	t.Helper()
	id, ok := callV2(t, f, call, "ping", map[string]any{})["result"].(map[string]any)
	if !ok {
		t.Fatal("no identity")
	}
	return id
}

func TestATapMeantForTheReplacedAppIsRefused(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	before := identityOf(t, f, 1)
	replaceApp(t, f)
	got := tapFor(t, f, 2, before)
	if e, _ := got["error"].(map[string]any); e == nil || e["code"] != "stale-epoch" {
		t.Fatalf("a tap bound to the old app: %v", got)
	}
	if exists(filepath.Join(f.frames, "frostline-input-plan-1.bin")) {
		t.Fatal("its plan was written")
	}
	after := identityOf(t, f, 3)
	if after["epoch"] == before["epoch"] || after["generation"] != before["generation"] || !validEpoch(after["epoch"].(string)) {
		t.Fatalf("identity %v, before %v", after, before)
	}
	if again := identityOf(t, f, 4); again["epoch"] != after["epoch"] {
		t.Fatalf("the same app has two epochs: %v, %v", again, after)
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	if got := tapFor(t, f, 5, after); got["error"] != nil {
		t.Fatalf("a tap for the new app: %v", got["error"])
	}
}

func TestAReadCaughtByTheSwapWritesNothing(t *testing.T) {
	f := newFixtureWait(t, 0.2)
	f.start(t)
	if err := os.WriteFile(f.dev.counterPath("text"), []byte("57"), 0o600); err != nil {
		t.Fatal(err)
	}
	defer func() { publishHook = nil }()
	publishHook = func() { publishHook = nil; replaceApp(t, f) }
	got := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
	if got["error"] == nil || exists(filepath.Join(f.frames, "frostline-text-cmd-57.txt")) || exists(f.dev.counterPath("text")) {
		t.Fatalf("the new app's text channel starts at 1: answer %v", got)
	}
}

func TestAnUnreadableSwapRecordIsNoSwap(t *testing.T) {
	dir := t.TempDir()
	for text, want := range map[string]uint64{`{"cycle":3}`: 3, `{"cycle":"3"}`: 0, `{`: 0, ``: 0} {
		if err := os.WriteFile(filepath.Join(dir, "app-only.done"), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := appSwaps(dir); got != want {
			t.Errorf("%q: %d, want %d", text, got, want)
		}
	}
	if got := appSwaps(t.TempDir()); got != 0 {
		t.Error(got)
	}
}
