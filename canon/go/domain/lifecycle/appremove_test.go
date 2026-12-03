package lifecycle

import "testing"

func sp(s string) *string { return &s }

// The registry as `frostline app list` lists it on a team box: alice's and bob's own apps, and shared ones (frostline_human.list_apps).
func teamApps() []App {
	return []App{
		{Name: "alice/Notes", Display: "Notes", BundleID: sp("dev.alice.notes"), Owner: sp("alice"), Path: "/s/apps/alice/Notes.app"},
		{Name: "alice/Wiki", Display: "Wikipedia", BundleID: sp("org.wiki"), Owner: sp("alice"), Path: "/s/apps/alice/Wiki.app"},
		{Name: "bob/Notes", Display: "Notes", BundleID: sp("dev.bob.notes"), Owner: sp("bob"), Path: "/s/apps/bob/Notes.app"},
		{Name: "Wikipedia", Display: "Wikipedia", BundleID: sp("org.wiki"), Owner: sp("carol"), Shared: true, Path: "/s/apps/Wikipedia.app"},
		{Name: "Ice Cubes", Display: "Ice Cubes", BundleID: sp("com.icecubes"), Shared: true, Path: "/s/apps/Ice Cubes.app"},
	}
}

// The answers are frostline_human.resolve_registry_app's: the caller's own apps first, then the shared ones, another member's
// only as OWNER/NAME, and exactly one app or none.
func TestResolveAppAsTheRegistryDoes(t *testing.T) {
	for _, c := range []struct {
		name, caller, want string
	}{
		{"Notes", "alice", "/s/apps/alice/Notes.app"}, // her own before bob's
		{"notes", "alice", "/s/apps/alice/Notes.app"}, // folded
		{"Notes", "bob", "/s/apps/bob/Notes.app"},
		{"Notes", "carol", ""},                                // two members' Notes, none of hers, none shared
		{"alice/Notes", "bob", "/s/apps/alice/Notes.app"},     // another member's, by owner/name
		{"alice/Notes.app", "bob", "/s/apps/alice/Notes.app"}, // with the suffix
		{"alice/notes", "bob", ""},                            // owner/name is exact
		{"Wikipedia", "alice", "/s/apps/alice/Wiki.app"},      // her own app is the shared one's display name too: hers wins
		{"Wikipedia", "bob", "/s/apps/Wikipedia.app"},
		{"icecubes", "bob", "/s/apps/Ice Cubes.app"}, // folded name
		{"com.icecubes", "bob", "/s/apps/Ice Cubes.app"},
		{"cubes", "bob", "/s/apps/Ice Cubes.app"}, // the one name that holds it
		{"notes", "", ""},                         // a box with no accounts: three apps called Notes? two of them
		{"alice/Wiki", "", "/s/apps/alice/Wiki.app"},
		{"settings", "alice", ""}, {"Safari.app", "alice", ""}, {"iOS Settings", "", ""}, // the runtime's own apps are not the registry's
		{"", "alice", ""},
		{"dev", "bob", ""},
	} {
		got, ok := ResolveApp(teamApps(), c.name, c.caller, true)
		if c.want == "" && ok || c.want != "" && (!ok || got.Path != c.want) {
			t.Errorf("%q as %q: got %q %v, want %q", c.name, c.caller, got.Path, ok, c.want)
		}
	}
}

// remove does not take an app for a name that only some app's name holds: a repeat of `remove foo` must find foo gone, not take foobar.
func TestResolveAppForADestroyingVerbNeverMatchesByContaining(t *testing.T) {
	apps := []App{{Name: "foobar", Display: "Foo Bar", Path: "/s/foobar.app", Shared: true}}
	if got, ok := ResolveApp(apps, "foo", "", true); !ok || got.Path != "/s/foobar.app" {
		t.Fatalf("an app is started by the part of its name: %v %v", got, ok)
	}
	if got, ok := ResolveApp(apps, "foo", "", false); ok {
		t.Fatalf("remove took %v for 'foo'", got)
	}
	if got, ok := ResolveApp(apps, "foo-bar", "alice", false); !ok || got.Path != "/s/foobar.app" {
		t.Fatalf("a folded name is still a name: %v %v", got, ok)
	}
}
