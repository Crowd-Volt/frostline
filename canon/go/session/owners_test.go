package session

import (
	"path/filepath"
	"slices"
	"testing"
)

// A device's owners are the session its a-ID names and every session whose record names it; a plain device of the account
// that no record names has none (the Code Mode custody check reads this, service/custody.go).
func TestOwners(t *testing.T) {
	dir := t.TempDir()
	store, err := Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return dir
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	if owners := store.Owners("a-b"); !slices.Equal(owners, []ID{"b"}) {
		t.Fatalf("a-b before any record: %v", owners)
	}
	for _, id := range []ID{"b", "c"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.Update("c", func(r *Record) { r.Device = "named" }); err != nil {
		t.Fatal(err)
	}
	for device, want := range map[string][]ID{"a-b": {"b"}, "a-c": {"c"}, "named": {"c"}, "plain": nil, "a-": nil} {
		if got := store.Owners(device); !slices.Equal(got, want) {
			t.Errorf("Owners(%q) = %v, want %v", device, got, want)
		}
	}
}

// The core reads the records a harness writes whatever XDG_STATE_HOME the harness set, and the records of a serve token's scope:
// both live under the account's Frostline state, which the core's unit names by FROSTLINE_STATE (REVIEW-2006 G7).
func TestTheCoreSeesTheRecordsAHarnessWrites(t *testing.T) {
	home := t.TempDir()
	env := func(pairs ...string) func(string) string {
		return func(key string) string {
			for i := 0; i+1 < len(pairs); i += 2 {
				if pairs[i] == key {
					return pairs[i+1]
				}
			}
			return ""
		}
	}
	harness, err := Open(env("HOME", home, "XDG_STATE_HOME", t.TempDir()))
	if err != nil {
		t.Fatal(err)
	}
	token, err := Open(env("HOME", home, "XDG_STATE_HOME", t.TempDir(), ScopeEnv, "tok-0123456789ab"))
	if err != nil {
		t.Fatal(err)
	}
	for store, id := range map[*Store]ID{harness: "sessw", token: "sesst"} {
		if _, serr := store.Start(id, StartOptions{Kind: KindMCP, Keep: true}); serr != nil {
			t.Fatal(serr)
		}
		if _, uerr := store.Update(id, func(r *Record) { r.Device = "dev-" + string(id) }); uerr != nil {
			t.Fatal(uerr)
		}
	}
	core, err := Open(env("FROSTLINE_STATE", filepath.Join(home, ".local", "state", "frostline")))
	if err != nil {
		t.Fatal(err)
	}
	for device, want := range map[string][]ID{"dev-sessw": {"sessw"}, "dev-sesst": {"sesst"}} {
		if got := core.Owners(device); !slices.Equal(got, want) {
			t.Errorf("the core's Owners(%q) = %v, want %v", device, got, want)
		}
	}
	if token.Read("sessw") != nil || harness.Read("sesst") != nil {
		t.Error("a token's scope and the account's sessions read each other's records by id")
	}
	if _, err := Open(env("HOME", home, ScopeEnv, "../up")); err == nil {
		t.Error("a scope that is not a name was accepted")
	}
}
