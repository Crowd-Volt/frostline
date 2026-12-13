package callerio

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"frostline/schema"
)

func withState(t *testing.T, state string) {
	t.Helper()
	file := filepath.Join(t.TempDir(), "state")
	if err := os.WriteFile(file, []byte(state+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	old := stateFile
	stateFile = file
	t.Cleanup(func() { stateFile = old })
}

func TestInstalledAppPath(t *testing.T) {
	withState(t, "/var/lib/frostline")
	for path, want := range map[string]bool{
		"/var/lib/frostline/apps/bob/Foo.app":            true,
		"/var/lib/frostline/apps/Shared.app":             true,
		"/var/lib/frostline/apps/alice/Foo.app":          true, // the service refuses it; the client only forwards the name
		"/var/lib/frostline/apps/bob/Foo.app/Info.plist": false,
		"/var/lib/frostline/apps/bob":                    false,
		"/var/lib/frostline/apps":                        false,
		"/var/lib/frostline/home/x/Foo.app":              false,
		"/home/bob/build/Foo.app":                        false,
		"/var/lib/frostline/apps/../home/Foo.app":        false,
	} {
		if got := installedAppPath(path); got != want {
			t.Errorf("installedAppPath(%q) = %v, want %v", path, got, want)
		}
	}
	stateFile = filepath.Join(t.TempDir(), "missing")
	if installedAppPath("/var/lib/frostline/apps/bob/Foo.app") {
		t.Error("no state file must not mark a path as installed")
	}
}

// A member cannot stat STATE/apps; the installed path then goes to the service as written (it maps or refuses it), while
// any other unreadable app path still fails in the client.
func TestPrepareForwardsUnreadableInstalledAppPath(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads a mode-000 folder")
	}
	state := t.TempDir()
	withState(t, state)
	apps := filepath.Join(state, "apps")
	if err := os.MkdirAll(filepath.Join(apps, "bob", "Foo.app"), 0o700); err != nil {
		t.Fatal(err)
	}
	other := filepath.Join(t.TempDir(), "locked")
	if err := os.MkdirAll(filepath.Join(other, "Foo.app"), 0o700); err != nil {
		t.Fatal(err)
	}
	for _, dir := range []string{apps, other} {
		if err := os.Chmod(dir, 0); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = os.Chmod(dir, 0o700) }) //nolint:gosec // a test folder must be searchable again for TempDir cleanup
	}
	grammar := &schema.Grammar{Arguments: []*schema.Argument{{Name: "app", IOKind: schema.AppOrPath}}}
	installed := filepath.Join(apps, "bob", "Foo.app")
	raw, _ := json.Marshal(installed)
	args := schema.RawArgs{"app": raw}
	transfer, err := Prepare(t.Context(), grammar, args, "", true)
	if err != nil {
		t.Fatalf("installed app path refused in the client: %v", err)
	}
	transfer.Close()
	if len(transfer.Files) != 0 || string(args["app"]) != string(raw) {
		t.Fatalf("installed app path was not forwarded as written: %s, %d files", args["app"], len(transfer.Files))
	}
	raw, _ = json.Marshal(filepath.Join(other, "Foo.app"))
	if transfer, err = Prepare(t.Context(), grammar, schema.RawArgs{"app": raw}, "", true); err == nil {
		transfer.Close()
		t.Fatal("an unreadable path outside STATE/apps was forwarded")
	}
}
