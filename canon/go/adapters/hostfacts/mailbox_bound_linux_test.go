package hostfacts_test

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// density-6: a device's frames folder only grew, one claim, start mark and result per answered
// command, and every guest lookup of a name not there yet lists the whole folder. The mailbox keeps its newest 64 commands'
// files and every 32nd answered command removes the consumed ones below that (frostline_core.prune_mailbox, the same numbers).
func TestManyCommandsLeaveABoundedMailbox(t *testing.T) {
	mailbox, folder := newMailbox(t)
	outside := filepath.Join(t.TempDir(), "host-file")
	if err := os.WriteFile(outside, []byte("host"), 0o600); err != nil {
		t.Fatal(err)
	}
	// a link the guest put at a consumed name, and a hosted process's channel (numbered from the files present)
	if err := os.Symlink(outside, filepath.Join(folder, "frostline-text-cmd-5.taken")); err != nil {
		t.Fatal(err)
	}
	kept := []string{"frostline-hosted-9-text-result-1.json", "frostline-hosted-9-text-cmd-1.taken"}
	for _, name := range kept {
		if err := os.WriteFile(filepath.Join(folder, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	stop := observer(t, folder, "frostline-text-cmd-", func(string, string) string { return `{"status":"ok"}` })
	const commands = 100
	for range commands {
		if _, err := mailbox.Command(context.Background(), "tree", "all", 5*time.Second); err != nil {
			t.Fatal(err)
		}
	}
	stop()
	results, err := filepath.Glob(filepath.Join(folder, "frostline-text-result-*.json"))
	if err != nil {
		t.Fatal(err)
	}
	if len(results) > 64+32 {
		t.Fatalf("%d results kept after %d commands: the mailbox only grows", len(results), commands)
	}
	for k := commands - 8; k <= commands; k++ { // record_tree_changed reads the newest 8
		if _, err := os.Stat(filepath.Join(folder, "frostline-text-result-"+strconv.Itoa(k)+".json")); err != nil {
			t.Fatalf("result %d is gone: %v", k, err)
		}
	}
	if _, err := os.Lstat(filepath.Join(folder, "frostline-text-cmd-5.taken")); !os.IsNotExist(err) {
		t.Fatalf("the link at a consumed name stays: %v", err)
	}
	if body, err := os.ReadFile(outside); err != nil || string(body) != "host" { //nolint:gosec // a test file
		t.Fatalf("the link was followed: %q %v", body, err)
	}
	for _, name := range append(kept, "frostline-text-cmd-1.txt") { // a command file is the guest's to claim: never removed
		if _, err := os.Lstat(filepath.Join(folder, name)); err != nil {
			t.Fatalf("%s was removed: %v", name, err)
		}
	}
}

// SEC-2957 F1: the guest renames its frames folder away and puts a link to a host folder of consumed names at its path. The
// mailbox prunes through the descriptor it pinned, so command 96 prunes the moved folder and nothing through the link.
func TestAPruneAfterTheFolderIsSwappedForALinkNeverReachesThroughIt(t *testing.T) {
	mailbox, folder := newMailbox(t)
	answer := func(string, string) string { return `{"status":"ok"}` }
	stop := observer(t, folder, "frostline-text-cmd-", answer)
	for range 95 {
		if _, err := mailbox.Command(context.Background(), "tree", "all", 5*time.Second); err != nil {
			t.Fatal(err)
		}
	}
	stop()
	host := filepath.Join(t.TempDir(), "host")
	if err := os.Mkdir(host, 0o700); err != nil {
		t.Fatal(err)
	}
	var outside []string
	for k := 1; k <= 10; k++ {
		for _, form := range []string{"frostline-text-cmd-%d.taken", "frostline-text-cmd-%d.started", "frostline-text-result-%d.json"} {
			name := filepath.Join(host, strings.Replace(form, "%d", strconv.Itoa(k), 1))
			if err := os.WriteFile(name, []byte("x"), 0o600); err != nil {
				t.Fatal(err)
			}
			outside = append(outside, name)
		}
	}
	moved := folder + ".moved"
	if err := os.Rename(folder, moved); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(host, folder); err != nil {
		t.Fatal(err)
	}
	stop = observer(t, moved, "frostline-text-cmd-", answer)
	if _, err := mailbox.Command(context.Background(), "tree", "all", 5*time.Second); err != nil { // command 96 prunes
		t.Fatal(err)
	}
	stop()
	for _, name := range outside {
		if _, err := os.Lstat(name); err != nil {
			t.Fatalf("the prune reached through the link at the swapped folder: %v", err)
		}
	}
	if _, err := os.Lstat(filepath.Join(moved, "frostline-text-result-1.json")); !os.IsNotExist(err) {
		t.Fatalf("the pinned folder was not pruned: %v", err)
	}
}
