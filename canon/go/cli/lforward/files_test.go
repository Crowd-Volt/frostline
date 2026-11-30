package lforward

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestTheAllowlistStartsEmptyAndRoundTrips(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	if len(store.Allowed("c")) != 0 {
		t.Fatal("a fresh machine allows something")
	}
	if list, err := store.Allow("c", "localhost:8081", "metro.local:8081"); err != nil || len(list) != 2 {
		t.Fatalf("%v %v", list, err)
	}
	if list, err := store.Allow("c", "localhost:8081"); err != nil || len(list) != 2 {
		t.Fatalf("a repeated entry was added twice: %v %v", list, err)
	}
	if list, err := store.Disallow("c", "localhost:8081"); err != nil || len(list) != 1 || list[0] != "metro.local:8081" {
		t.Fatalf("%v %v", list, err)
	}
	info, err := os.Stat(store.allowPath("c"))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("%v %v", info, err)
	}
}

// A file this machine cannot trust allows nothing: writable by others, a link, damaged.
func TestAnUntrustedAllowlistAllowsNothing(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	if _, err := store.Allow("c", "localhost:8081"); err != nil {
		t.Fatal(err)
	}
	path := store.allowPath("c")
	if err := os.Chmod(path, 0o666); err != nil { //nolint:gosec // the test makes it writable by others
		t.Fatal(err)
	}
	if len(store.Allowed("c")) != 0 {
		t.Fatal("an allowlist anyone can write was believed")
	}
	_ = os.Remove(path)
	target := filepath.Join(store.Root, "target.json")
	if err := writePrivate(target, []byte(`{"targets":["localhost:8081"]}`)); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	if len(store.Allowed("c")) != 0 {
		t.Fatal("an allowlist that is a link was believed")
	}
	_ = os.Remove(path)
	_ = writePrivate(path, []byte(`{"targets":`))
	if len(store.Allowed("c")) != 0 {
		t.Fatal("a damaged allowlist was believed")
	}
}

func TestAForwardFolderAnotherAccountCouldWriteIsRefused(t *testing.T) {
	dir := filepath.Join(privateRoot(t), "forward")
	if err := os.Mkdir(dir, 0o777); err != nil { //nolint:gosec // the test makes an open folder
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o777); err != nil { //nolint:gosec // as above
		t.Fatal(err)
	}
	if err := ensurePrivateDir(dir); err == nil {
		t.Fatal("a folder others can write was accepted")
	}
}

func TestOnlyOneDaemonHoldsAForwardsLock(t *testing.T) {
	path := filepath.Join(privateRoot(t), "x.lock")
	first, err := AcquireLock(path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = AcquireLock(path); err == nil {
		t.Fatal("two daemons took one lock")
	}
	if !LockHeld(path) {
		t.Fatal("a held lock reads as free")
	}
	_ = first.Close()
	if LockHeld(path) {
		t.Fatal("a released lock reads as held")
	}
}

// An entry an agent's tool added is marked in the file and shown as such; the person's own entries and commands are unchanged,
// and the person's allow of an agent's entry makes it theirs.
func TestAnAgentsAllowlistEntriesAreMarkedAndThePersonsAreNot(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	agent := AddedFrom("agent:s1")
	odd := AddedFrom("agent:../x")
	if agent == nil || agent.Session != "s1" || AddedFrom("") != nil || AddedFrom("person:s1") != nil || odd == nil || odd.Session != "" {
		t.Fatalf("AddedFrom: %+v %+v", agent, odd)
	}
	if _, err := store.Allow("c", "localhost:5432"); err != nil {
		t.Fatal(err)
	}
	if _, err := store.AllowAs("c", agent, "localhost:5432", "localhost:8081"); err != nil {
		t.Fatal(err)
	}
	by := store.AddedBy("c")
	if len(by) != 1 || by["localhost:8081"] != (Added{Source: "agent", Session: "s1"}) {
		t.Fatalf("an agent marked the person's entry or missed its own: %v", by)
	}
	if got := store.Describe("c"); got != "localhost:5432, localhost:8081 (added by an agent session s1)" {
		t.Fatalf("%q", got)
	}
	data, _ := os.ReadFile(store.allowPath("c"))
	if !strings.Contains(string(data), `"added_by"`) || !strings.Contains(string(data), `"targets"`) {
		t.Fatalf("the file: %s", data)
	}
	if list, err := store.Allow("c", "localhost:8081"); err != nil || len(list) != 2 || len(store.AddedBy("c")) != 0 {
		t.Fatalf("the person's own allow left the agent's mark: %v %v %v", list, err, store.AddedBy("c"))
	}
	if _, err := store.AllowAs("c", agent, "[::1]:3000"); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Disallow("c", "[::1]:3000"); err != nil || len(store.AddedBy("c")) != 0 {
		t.Fatalf("a removed entry kept its mark: %v %v", err, store.AddedBy("c"))
	}
	// A file written before the marks existed still reads, with every entry the person's.
	_ = writePrivate(store.allowPath("old"), []byte(`{"targets":["a:1"]}`))
	if len(store.Allowed("old")) != 1 || len(store.AddedBy("old")) != 0 {
		t.Fatalf("an older file: %v %v", store.Allowed("old"), store.AddedBy("old"))
	}
}
