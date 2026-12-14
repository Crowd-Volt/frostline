package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an
// answer.
func TestSceneStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, ok := parseSceneStatus("foreground=0 seq=1796907538817000000 scene=0")
	if !ok || good.foreground != 0 || good.seq != 1796907538817000000 || good.errno != 0 {
		t.Fatalf("good line: %+v %v", good, ok)
	}
	if back, ok := parseSceneStatus("foreground=1 seq=7 scene=38"); !ok || back.foreground != 1 || back.errno != 38 {
		t.Fatalf("errno line: %+v %v", back, ok)
	}
	for _, line := range []string{
		"", "foreground=-1 seq=7 scene=22", "foreground=2 seq=7 scene=0", "foreground=0 seq=x scene=0", "foreground=0 seq=7",
		"foreground=0 seq=7 scene=0 extra=1", "scene=0 seq=7 foreground=0", "foreground=0 seq=-7 scene=0",
	} {
		if got, ok := parseSceneStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeSceneHost answers each new request in frames as the display host's follower does, with errno, until the test ends.
func fakeSceneHost(t *testing.T, frames string, errno int) {
	t.Helper()
	done := make(chan struct{})
	t.Cleanup(func() { close(done) })
	go func() {
		seen := ""
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			raw, err := os.ReadFile(filepath.Join(frames, sceneForegroundFile)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			want, seq, _ := strings.Cut(strings.TrimSpace(seen), " ")
			line := fmt.Sprintf("foreground=%s seq=%s scene=%d\n", want, seq, errno)
			stage := filepath.Join(frames, ".status")
			if os.WriteFile(stage, []byte(line), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, sceneForegroundStatus))
			}
		}
	}()
}

func sceneFrames(t *testing.T) (*guest.Directory, string) {
	t.Helper()
	root := t.TempDir()
	frames := filepath.Join(root, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	anchor, err := os.Open(root) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = anchor.Close() })
	dir, err := guest.Open(context.Background(), anchor, "frames", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = dir.Close() })
	return dir, frames
}

// Home, then the return, then Home again: every request after the first replaces the one before (lab 7, 12-10: the second was
// refused because a publish never replaces a name, and device foreground failed).
func TestSceneRequestsFollowEachOtherAndTheBackgroundIsReadBack(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	fakeSceneHost(t, frames, 0)
	for i, foreground := range []bool{false, true, false, true} {
		state, err := askScene(t.Context(), dir, foreground, 5*time.Second)
		if err != nil || state.Foreground != foreground || state.Errno != 0 {
			t.Fatalf("request %d (foreground=%v): %+v %v", i, foreground, state, err)
		}
		if got := sceneHold(t.Context(), dir); (got == ports.SceneHome) == foreground {
			t.Fatalf("request %d: hold=%v after foreground=%v", i, got, foreground)
		}
	}
}

func TestASceneRequestCarriesTheHostsErrnoAndTimesOutWithNoHost(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	fakeSceneHost(t, frames, 38)
	state, err := askScene(t.Context(), dir, false, 5*time.Second)
	if err != nil || state.Errno != 38 || sceneHold(t.Context(), dir) != ports.SceneShown {
		t.Fatalf("ENOSYS answer: %+v %v (a refused Home is not the background)", state, err)
	}
	silent, _ := sceneFrames(t)
	_, err = askScene(t.Context(), silent, false, 50*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut {
		t.Fatalf("no host: %v, want a timed-out read", err)
	}
}

// device lock: the record holds only the background request it was written on. A return to the foreground (any new request)
// makes it stale, an unlock removes it and says where the app was, and a lock of a shown app is refused (nothing is written).
func TestTheLockRecordHoldsOnlyItsOwnBackgroundRequest(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	fakeSceneHost(t, frames, 0)
	if err := markLocked(t.Context(), dir, true); !errors.Is(err, errNotBackground) {
		t.Fatalf("lock of a shown app: %v, want refused", err)
	}
	if _, err := askScene(t.Context(), dir, false, 5*time.Second); err != nil {
		t.Fatal(err)
	}
	if err := markLocked(t.Context(), dir, true); err != nil {
		t.Fatal(err)
	}
	if got := sceneHold(t.Context(), dir); got != ports.SceneLocked {
		t.Fatalf("after lock: %v", got)
	}
	if err := markLocked(t.Context(), dir, false); err != nil { // a second record replaces the first
		t.Fatal(err)
	}
	shown, err := clearLock(t.Context(), dir)
	if err != nil || shown || sceneHold(t.Context(), dir) != ports.SceneHome {
		t.Fatalf("unlock: shown=%v %v, hold %v", shown, err, sceneHold(t.Context(), dir))
	}
	if shown, err = clearLock(t.Context(), dir); err != nil || shown {
		t.Fatalf("second unlock: %v %v", shown, err)
	}
	if err = markLocked(t.Context(), dir, true); err != nil {
		t.Fatal(err)
	}
	if _, err = askScene(t.Context(), dir, true, 5*time.Second); err != nil {
		t.Fatal(err)
	}
	if _, err = askScene(t.Context(), dir, false, 5*time.Second); err != nil {
		t.Fatal(err)
	}
	if got := sceneHold(t.Context(), dir); got != ports.SceneHome {
		t.Fatalf("a lock record of an earlier request: %v, want home", got)
	}
}

// The guest can write the lock record too: only the exact shape is one.
func TestALockRecordOfAnotherShapeIsNone(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	for _, line := range []string{"7", "7 2", "x 1", "-7 1", "7 1 extra", " 7 1"} {
		if err := os.WriteFile(filepath.Join(frames, sceneLockFile), []byte(line+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if seq, _, ok := readSceneLock(t.Context(), dir); ok {
			t.Errorf("%q read as a record of %d", line, seq)
		}
	}
}
