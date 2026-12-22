package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/service"
)

// testRuntime names the runtime folder the test binary made; a helper process it starts finds it set and uses the same one.
const testRuntime = "FROSTLINE_TEST_RUNTIME_DIR"

// ownRuntimeFolder gives the tests, and the processes they start, a runtime folder of their own. The account's real one holds the
// launch boosts of its real devices, and a core built by a test would work on them. The function it returns removes the folder.
func ownRuntimeFolder() func() {
	if os.Getenv(testRuntime) != "" {
		return func() {}
	}
	dir, err := os.MkdirTemp("", "frostline-core-run")
	if err == nil {
		err = errors.Join(os.Setenv(testRuntime, dir), os.Setenv("XDG_RUNTIME_DIR", dir))
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "the tests' runtime folder:", err)
		os.Exit(2)
	}
	return func() { _ = os.RemoveAll(dir) }
}

func TestTheTestsDoNotUseTheAccountsRuntimeFolder(t *testing.T) {
	t.Parallel()
	dir := os.Getenv("XDG_RUNTIME_DIR")
	if dir == "" || strings.HasPrefix(filepath.Clean(dir)+"/", "/run/user/") {
		t.Fatalf("XDG_RUNTIME_DIR is %q: a core built here would sweep the launch boosts of the account's real devices", dir)
	}
}

// A core that does not hold the socket leaves the boost notes alone: they can belong to the core that does, and to a device that is
// still booting under it.
func TestOnlyACoreThatStartsServingSweepsTheLaunchBoosts(t *testing.T) {
	run := t.TempDir()
	t.Setenv("XDG_RUNTIME_DIR", run)
	notes := filepath.Join(run, "frostline", "share-boost")
	if err := os.MkdirAll(notes, 0o700); err != nil {
		t.Fatal(err)
	}
	note := filepath.Join(notes, "rev-1.json")
	if err := os.WriteFile(note, []byte("{}"), 0o600); err != nil { // names no unit, so a sweep only removes it
		t.Fatal(err)
	}
	state, store, uid := t.TempDir(), testOwners(t), uint32(os.Getuid()) //nolint:gosec // a uid is never negative here
	bridge := &legacyBridge{owners: store}
	bridge.archives.sessions = store
	families, closeNatives, err := coreFamilies(t.Context(), bridge, store, catalog(),
		func(string) (uint32, error) { return 0, errors.New("not a member") }, nil, newBlobStore(state, &bridge.archives),
		t.TempDir(), state, uid, "owner")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = closeNatives() })
	if _, err := os.Stat(note); err != nil {
		t.Fatalf("building the core's verbs swept the notes: %v", err)
	}
	internal := slices.IndexFunc(families, func(f service.Family) bool { return f.Name == "internal" }) // it serves _session, which boosts
	if internal < 0 || families[internal].Start == nil {
		t.Fatal("nothing sweeps the launch boosts when the core starts to serve")
	}
	families[internal].Start(t.Context()) // main starts the families once it holds the socket
	if _, err := os.Stat(note); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the core that serves did not sweep the notes: %v", err)
	}
}
