//go:build linux

// REVIEW-1785 probe (throwaway; goes in canon/go/adapters/appstore/).
package appstore

import (
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"frostline/ports"
)

// An owner folder that is a link (an admin put a member's apps on another disk): removing the last app reached through it
// must not unlink the folder while other things live behind it. Stock: Path.rmdir() on a link is ENOTDIR, kept.
func TestProbeOwnerFolderLinkIsNotUnlinked(t *testing.T) {
	s := Store{State: t.TempDir()}
	fileApp(t, s, "alice", &ports.AppPlan{})
	apps := filepath.Join(s.State, "apps")
	disk := filepath.Join(t.TempDir(), "alice-disk")
	if err := os.Rename(filepath.Join(apps, "alice"), disk); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(disk, "notes.txt"), []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(disk, filepath.Join(apps, "alice")); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Remove(picks("alice/Demo")); err != nil {
		t.Logf("remove: %v", err)
	}
	if _, err := os.Lstat(filepath.Join(apps, "alice")); err != nil {
		t.Errorf("the owner folder link was unlinked though %s holds notes.txt: %v", disk, err)
	}
}

// A sidecar that cannot be removed: the error path deletes the moved tree anyway.
func TestProbeSidecarFailureStillDeletesTheTree(t *testing.T) {
	s := Store{State: t.TempDir()}
	rel := fileApp(t, s, "alice", &ports.AppPlan{})
	launch := filepath.Join(s.State, "apps", "alice", "Demo.launch.json")
	if err := os.MkdirAll(filepath.Join(launch, "x"), 0o750); err != nil {
		t.Fatal(err)
	}
	_, err := s.Remove(picks(rel))
	_, statErr := os.Stat(filepath.Join(s.State, "apps", "alice", "Demo.app"))
	t.Logf("err=%v; app present=%v", err, statErr == nil)
	if err != nil && statErr != nil {
		t.Logf("NOTE: remove answered an error but the app is gone")
	}
}

// Concurrent removes of one app: exactly one wins, the others find none; nothing outside goes.
func TestProbeConcurrentRemoves(t *testing.T) {
	s := Store{State: t.TempDir()}
	rel := fileApp(t, s, "alice", &ports.AppPlan{})
	fileApp(t, s, "bob", &ports.AppPlan{})
	var wg sync.WaitGroup
	var mu sync.Mutex
	wins, none := 0, 0
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, err := s.Remove(picks(rel))
			mu.Lock()
			defer mu.Unlock()
			switch {
			case err == nil:
				wins++
			case errors.Is(err, ports.ErrNoApp):
				none++
			default:
				t.Errorf("unexpected %v", err)
			}
		}()
	}
	wg.Wait()
	if wins != 1 || none != 7 {
		t.Errorf("wins %d none %d", wins, none)
	}
	if _, err := os.Stat(filepath.Join(s.State, "apps", "bob", "Demo.app", "Info.plist")); err != nil {
		t.Errorf("bob's app hit")
	}
}

// The sweep: a dead `.removed-*` holding a link out and a hard-to-reach tree; nothing outside is followed; an owner's folder
// and a non-dot dir with the prefix inside an owner folder are left.
func TestProbeSweepStaysInside(t *testing.T) {
	s := Store{State: t.TempDir()}
	fileApp(t, s, "alice", &ports.AppPlan{})
	apps := filepath.Join(s.State, "apps")
	outside := filepath.Join(t.TempDir(), "keep")
	_ = os.MkdirAll(outside, 0o750)
	_ = os.WriteFile(filepath.Join(outside, "f"), []byte("x"), 0o600)
	dead := filepath.Join(apps, ".removed-0011223344556677")
	_ = os.MkdirAll(filepath.Join(dead, "Res"), 0o750)
	_ = os.Symlink(outside, filepath.Join(dead, "Res", "out"))
	_ = os.Symlink(filepath.Join(apps, "alice"), filepath.Join(dead, "alice"))
	inOwner := filepath.Join(apps, "alice", ".removed-Demo.app-123") // stock's leftover name inside an owner folder
	_ = os.MkdirAll(inOwner, 0o750)
	old := time.Now().Add(-3 * time.Hour)
	for _, p := range []string{dead, inOwner, filepath.Join(apps, "alice")} {
		_ = os.Chtimes(p, old, old)
	}
	NewStore(s.State)
	if _, err := os.Lstat(dead); err == nil {
		t.Errorf("dead tree kept")
	}
	if _, err := os.Stat(filepath.Join(outside, "f")); err != nil {
		t.Errorf("followed a link out")
	}
	if _, err := os.Stat(filepath.Join(apps, "alice", "Demo.app", "Info.plist")); err != nil {
		t.Errorf("followed a link to the owner folder")
	}
	if _, err := os.Stat(inOwner); err != nil {
		t.Logf("inner leftover swept")
	} else {
		t.Logf("NOTE: stock's leftover inside an owner folder is not swept (parity with stock: never was)")
	}
}

// A removed app keeps its own mtime after the rename (the sweep's premise), on this fs.
func TestProbeRenameKeepsMtime(t *testing.T) {
	s := Store{State: t.TempDir()}
	rel := fileApp(t, s, "alice", &ports.AppPlan{})
	app := filepath.Join(s.State, "apps", "alice", "Demo.app")
	old := time.Now().Add(-3 * time.Hour)
	_ = os.Chtimes(app, old, old)
	plan := picks(rel)
	var moved string
	plan.Busy = func(func(string) bool) *ports.AppError { return nil }
	unlock, _ := s.lock()
	unlock()
	m, err := s.takeOut(plan)
	if err != nil {
		t.Fatal(err)
	}
	moved = m.old
	info, err := os.Stat(moved)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("moved mtime age %v", time.Since(info.ModTime()).Round(time.Minute))
	_ = os.RemoveAll(moved)
}

// Locate: a link named X.app to an owner folder names a different registry entry (apps/OWNER.app).
func TestProbeLocateOwnerFolderLink(t *testing.T) {
	s := Store{State: t.TempDir()}
	fileApp(t, s, "alice", &ports.AppPlan{})
	link := filepath.Join(t.TempDir(), "x.app")
	_ = os.Symlink(filepath.Join(s.State, "apps", "alice"), link)
	rel, ok := s.Locate(link)
	t.Logf("Locate(link to apps/alice) = %q %v", rel, ok)
}

// Same, with a second app behind the link: removing one app must not take the member's other app out of the registry.
func TestProbeOwnerFolderLinkKeepsOtherApps(t *testing.T) {
	s := Store{State: t.TempDir()}
	fileApp(t, s, "alice", &ports.AppPlan{})
	apps := filepath.Join(s.State, "apps")
	disk := filepath.Join(t.TempDir(), "alice-disk")
	if err := os.Rename(filepath.Join(apps, "alice"), disk); err != nil {
		t.Fatal(err)
	}
	if err := os.CopyFS(filepath.Join(disk, "Other.app"), os.DirFS(filepath.Join(disk, "Demo.app"))); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(disk, filepath.Join(apps, "alice")); err != nil {
		t.Fatal(err)
	}
	_, err := s.Remove(picks("alice/Demo"))
	_, other := os.Stat(filepath.Join(apps, "alice", "Other.app", "Info.plist"))
	_, onDisk := os.Stat(filepath.Join(disk, "Other.app", "Info.plist"))
	t.Logf("remove err=%v; alice/Other in registry=%v; files on disk=%v", err, other == nil, onDisk == nil)
	if other != nil {
		t.Errorf("removing alice/Demo took alice/Other out of the registry")
	}
}
