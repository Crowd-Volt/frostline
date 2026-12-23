//go:build linux

package appstore

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// A launch's copy is held under the lock the cleanup asks for (frostline_core.prune_staged), by the folder and the receipt that the
// session's record names, and by nothing else.
func TestHoldCopyHoldsTheVeryCopyAgainstTheCleanup(t *testing.T) {
	s := testStore(t)
	copies := filepath.Join(s.State, "frostline-apps")
	dir := filepath.Join(copies, "com.example.demo-0123456789ab")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	body := []byte(`{"bundle_id":"com.example.demo"}`)
	if err := os.WriteFile(filepath.Join(dir, "receipt.json"), body, 0o600); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(body)
	receipt := hex.EncodeToString(sum[:])
	cleanup := func() bool { // whether the cleanup would take it now
		fd, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY, 0)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = unix.Close(fd) }()
		return unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB) == nil
	}
	one, ok := s.HoldCopy(t.Context(), dir, receipt)
	if !ok || cleanup() {
		t.Fatalf("held %v, and the cleanup would take it", ok)
	}
	two, ok := s.HoldCopy(t.Context(), dir, receipt) // two devices of one build start again
	if !ok {
		t.Fatal("a second launch cannot hold it")
	}
	one()
	if cleanup() {
		t.Fatal("the cleanup takes it from the second launch")
	}
	two()
	if !cleanup() {
		t.Fatal("it is held for ever")
	}
	link := filepath.Join(copies, "com.example.demo-ba9876543210")
	if err := os.Symlink(dir, link); err != nil {
		t.Fatal(err)
	}
	elsewhere := filepath.Join(s.State, "other", filepath.Base(dir))
	if err := os.CopyFS(elsewhere, os.DirFS(dir)); err != nil {
		t.Fatal(err)
	}
	for what, c := range map[string][2]string{
		"another build in the folder": {dir, receipt[1:] + "0"},
		"no receipt named":            {dir, ""},
		"a folder that is gone":       {dir + "0", receipt},
		"a link":                      {link, receipt},
		"a folder of another place":   {elsewhere, receipt},
	} {
		if _, held := s.HoldCopy(t.Context(), c[0], c[1]); held {
			t.Errorf("%s was held", what)
		}
	}
	taking, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(taking) }()
	if unix.Flock(taking, unix.LOCK_EX|unix.LOCK_NB) != nil {
		t.Fatal("something still holds it")
	}
	release, ok := s.HoldCopy(t.Context(), dir, receipt)
	if !ok {
		t.Fatal("an app that locks its own folder would have no fork")
	}
	release()
	moved := time.AfterFunc(holdEvery*5, func() { _ = os.Rename(dir, filepath.Join(copies, ".prune-demo")) })
	defer moved.Stop()
	if _, held := s.HoldCopy(t.Context(), dir, receipt); held {
		t.Error("a copy the cleanup is taking away was held")
	}
	// taken away, and made again by another launch before the lock was free: the hold is on the copy that is there
	old := filepath.Join(copies, ".prune-demo")
	if err := errors.Join(os.CopyFS(dir+"-made", os.DirFS(old)), os.Rename(old, dir)); err != nil {
		t.Fatal(err)
	}
	again := time.AfterFunc(holdEvery*5, func() {
		_ = os.Rename(dir, old)
		_ = os.Rename(dir+"-made", dir)
	})
	defer again.Stop()
	if release, ok = s.HoldCopy(t.Context(), dir, receipt); !ok || cleanup() {
		t.Fatalf("held %v, and the cleanup would take the new copy", ok)
	}
	release()
}

// The cleanup asks the core with nothing locked. It knows a copy that was given to a launch meanwhile by the time of its folder, the same
// way from both sides: later than before, and an hour ahead when the lock is somebody else's (test_one_copy has what the cleanup makes of it).
func TestACopyThatIsHeldIsMarked(t *testing.T) {
	core, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "frostline_core.py"))
	if err != nil {
		t.Fatal(err)
	}
	if want := fmt.Sprintf("\n_GIVEN_AHEAD = %d * 10**9\n", int(givenAhead.Seconds())); !strings.Contains(string(core), want) {
		t.Fatalf("frostline_core.py has another time than %q", want)
	}
	s := testStore(t)
	dir := filepath.Join(s.State, "frostline-apps", "com.example.demo-0123456789ab")
	if err = os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(dir, "receipt.json"), []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("{}"))
	marked := func() time.Time {
		t.Helper()
		release, ok := s.HoldCopy(t.Context(), dir, hex.EncodeToString(sum[:]))
		if !ok {
			t.Fatal("not held")
		}
		release()
		info, statErr := os.Stat(dir)
		if statErr != nil {
			t.Fatal(statErr)
		}
		return info.ModTime()
	}
	began := time.Now()
	one := marked()
	if one.Before(began.Add(-time.Millisecond)) || time.Since(one) < 0 {
		t.Fatalf("marked %v at %v", one, began)
	}
	if two := marked(); !two.After(one) {
		t.Fatalf("%v, then %v", one, two)
	}
	app, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY, 0) // it locks its own folder
	if err != nil || unix.Flock(app, unix.LOCK_EX|unix.LOCK_NB) != nil {
		t.Fatal("no lock")
	}
	ahead := marked()
	_ = unix.Close(app)
	if left := time.Until(ahead); left < givenAhead-time.Minute || left > givenAhead {
		t.Fatalf("%v ahead", left)
	}
	if later := marked(); !later.After(ahead) {
		t.Fatalf("a launch with the lock takes the mark back: %v, then %v", ahead, later)
	}
}

// A copy that was taken away and made again since it was opened is another folder, with a lock of its own.
func TestALockIsOnTheCopyThatIsThere(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "copy")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	fd, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	if !isAt(fd, dir) {
		t.Fatal("the folder is there")
	}
	if err := os.Rename(dir, dir+"-old"); err != nil || isAt(fd, dir) {
		t.Fatalf("it was moved away: %v", err)
	}
	if err := os.Mkdir(dir, 0o700); err != nil || isAt(fd, dir) {
		t.Fatalf("another one is there: %v", err)
	}
}
