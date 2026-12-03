package lforward

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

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

func TestLoopbackIsLocalhostAndTheLoopbackAddresses(t *testing.T) {
	for target, want := range map[string]bool{"localhost:8081": true, "LOCALHOST:1": true, "127.0.0.1:3000": true, "127.9.9.9:80": true, "[::1]:3000": true,
		"metro.local:8081": false, "192.0.2.5:80": false, "0.0.0.0:80": false, "[fe80::1]:80": false, "localhost.evil.test:80": false} {
		checked, err := ParseTarget(target)
		if err != nil {
			t.Fatal(err)
		}
		if got := Loopback(checked); got != want {
			t.Errorf("%s: loopback %t, want %t", target, got, want)
		}
	}
}

func TestWithCarriedAddsThisMachinesForwardsToTheBoxsReply(t *testing.T) {
	row := Row{State{ID: "8081", Reach: "127.100.0.1:8081", To: "localhost:8081", Health: "listening"}}
	got := string(WithCarried([]byte(`{"ok":true,"forwards":[]}`+"\n"), []Row{row}, true))
	if !strings.HasPrefix(got, `{"ok":true,"forwards":[],"carried":[{`) || !strings.HasSuffix(got, "}\n") || !strings.Contains(got, `"id":"8081"`) {
		t.Fatalf("%q", got)
	}
	if got := string(WithCarried([]byte(`{"ok":true}`), nil, true)); got != `{"ok":true,"carried":[]}`+"\n" {
		t.Fatalf("%q", got)
	}
	if got := string(WithCarried([]byte("✓ net status\n"), []Row{row}, false)); !strings.HasPrefix(got, "✓ net status\ncarried here: 8081 listening ") {
		t.Fatalf("%q", got)
	}
	if got := string(WithCarried([]byte("not json"), nil, true)); got != "not json" {
		t.Fatalf("%q", got)
	}
}
