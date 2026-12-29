package workspace

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/room"
)

var errNotATake = errors.New("not a take")

func bounds() *TakeBounds {
	return &TakeBounds{Cap: room.Take{MB: 3840, Frames: 50_000}, Whole: room.Usage{Bytes: 8 << 30, Inodes: 50_016}, Block: 4096}
}

// madeTake is a take as the core leaves one after its start: held at 100 MB and 1000 entries, named, no recorder yet.
func madeTake(t *testing.T, root, name string) string {
	t.Helper()
	take := filepath.Join(root, name)
	if err := os.MkdirAll(filepath.Join(take, "output"), 0o700); err != nil {
		t.Fatal(err)
	}
	for file, body := range map[string]string{"sizing": "100 1000\n", "identity.json": `{"device":"d1"}`, "worker.lock": "", takeOut: "/caller/x"} {
		if err := os.WriteFile(filepath.Join(take, file), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return take
}

func write(t *testing.T, path string, size int) {
	t.Helper()
	if err := os.WriteFile(path, make([]byte, size), 0o600); err != nil {
		t.Fatal(err)
	}
}

func count(t *testing.T, root string) TakesHeld {
	t.Helper()
	sum, err := CountTakes(t.Context(), root, 1000, bounds(), errNotATake)
	if err != nil {
		t.Fatal(err)
	}
	return sum
}

// A take holds what it can still reach until its recorder is gone, and what it uses from then on. Only a free lease of a recorder that
// named itself says so: not a last word in its folder while the lease is held, and not a free lease before there was one.
func TestATakeHoldsItsBoundUntilItsRecorderIsGone(t *testing.T) {
	root := t.TempDir()
	take := madeTake(t, root, "take-1000-a")
	most := room.Take{MB: 100, Frames: 1000}.Reserve(4096)
	if got := count(t, root); got.Owner != most || got.Held[0].Coming != got.Coming {
		t.Fatalf("before its recorder: %+v, want %+v", got, most)
	}
	lock, err := os.Open(filepath.Join(take, "worker.lock")) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	if lockErr := unix.Flock(int(lock.Fd()), unix.LOCK_SH); lockErr != nil {
		t.Fatal(lockErr)
	}
	write(t, filepath.Join(take, takeRecorder), 10)
	write(t, filepath.Join(take, "output", "recording-complete.json"), 10)
	if got := count(t, root); got.Owner != most || got.Kept.Bytes == 0 || got.Kept.Plus(got.Coming) != most {
		t.Fatalf("while its recorder holds the lease: %+v, want %+v", got, most)
	}
	if err := lock.Close(); err != nil {
		t.Fatal(err)
	}
	got := count(t, root)
	if got.Coming != (room.Usage{}) || got.Owner.Bytes > 1<<20 || got.Owner.Inodes != 8 || got.Held[0].Use != got.Owner {
		t.Fatalf("after it: %+v", got)
	}
	if h := got.Held[0]; h.Out != "/caller/x" || h.Device != "d1" {
		t.Fatalf("described as %+v", h)
	}
}

// Another account's takes are on the disk and in nobody's share but its own; what is being deleted counts until it is gone, whole when
// it cannot be read; what the core did not make is refused.
func TestCountTakesOfEveryKind(t *testing.T) {
	root := t.TempDir()
	write(t, filepath.Join(madeTake(t, root, "take-1001-b"), TakeExported), 0)
	write(t, filepath.Join(madeTake(t, root, TakeRetired+"take-1000-c"), "artifact.tar"), 2<<20)
	if err := os.Mkdir(filepath.Join(root, "blob-1000"), 0o700); err != nil {
		t.Fatal(err)
	}
	got := count(t, root)
	if got.Owner.Bytes < 2<<20 || got.Owner.Bytes > 3<<20 || got.Kept.Bytes <= got.Owner.Bytes || len(got.Held) != 0 || got.Coming != (room.Usage{}) {
		t.Fatalf("%+v", got)
	}
	if os.Geteuid() != 0 {
		shut := filepath.Join(root, TakeRetired+"take-1000-c", "output")
		if err := os.Chmod(shut, 0); err != nil {
			t.Fatal(err)
		}
		defer func() { _ = os.Chmod(shut, 0o700) }() //nolint:gosec // the test's own folder
		if whole := count(t, root); whole.Owner != bounds().Whole {
			t.Fatalf("a half-deleted take that cannot be read: %+v", whole.Owner)
		}
	}
	write(t, filepath.Join(root, "take-1000-file"), 1)
	if _, err := CountTakes(t.Context(), root, 1000, bounds(), errNotATake); !errors.Is(err, errNotATake) {
		t.Fatalf("a file under a take's name: %v", err)
	}
}

// A take no recorder ever took is over a minute after it was made, unless one named itself or the take was handed over.
func TestTakeNeverBegan(t *testing.T) {
	take := madeTake(t, t.TempDir(), "take-1000-a")
	if TakeNeverBegan(take) {
		t.Fatal("a take made now may still get its recorder")
	}
	old := time.Now().Add(-2 * takeStart)
	if err := os.Chtimes(filepath.Join(take, "identity.json"), old, old); err != nil {
		t.Fatal(err)
	}
	if !TakeNeverBegan(take) {
		t.Fatal("a take without a recorder is kept")
	}
	for _, name := range []string{takeRecorder, TakeExported} {
		write(t, filepath.Join(take, name), 0)
		if TakeNeverBegan(take) {
			t.Fatalf("a take with %s began", name)
		}
		if err := os.Remove(filepath.Join(take, name)); err != nil {
			t.Fatal(err)
		}
	}
}

// A recording keeps its own device awake, and its account's alone, until it is over: its recorder gone, whatever ended it, the take handed
// over, or no recorder in time.
func TestATakeRunsUntilItIsOver(t *testing.T) {
	state := t.TempDir()
	take := madeTake(t, filepath.Join(state, "core-io"), "take-1000-a")
	runs := func(when string, want bool) {
		t.Helper()
		if TakeRuns(state, 1000, "d1") != want {
			t.Errorf("%s: runs is not %v", when, want)
		}
		if TakeRuns(state, 1000, "d2") || TakeRuns(state, 100, "d1") {
			t.Errorf("%s: another device or account records", when)
		}
	}
	runs("just made", true)
	old := time.Now().Add(-2 * takeStart)
	if err := os.Chtimes(filepath.Join(take, "identity.json"), old, old); err != nil {
		t.Fatal(err)
	}
	runs("no recorder came", false)
	lock, err := os.Open(filepath.Join(take, "worker.lock")) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	if err := unix.Flock(int(lock.Fd()), unix.LOCK_SH); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(take, takeRecorder), 10)
	runs("its recorder writes", true)
	write(t, filepath.Join(take, TakeExported), 0)
	runs("handed over", false)
	if err := errors.Join(os.Remove(filepath.Join(take, TakeExported)), lock.Close()); err != nil {
		t.Fatal(err)
	}
	runs("its recorder was killed", false)
}

// A name that would break the line it is printed in, or is no folder, is not shown; a mark that is not the core's own is refused.
func TestATakesNotesAreReadAsTheCoreWroteThem(t *testing.T) {
	take := madeTake(t, t.TempDir(), "take-1000-a")
	for _, out := range []string{"/caller/a\nb", "relative", "", "/" + strings.Repeat("x", maxTakeNote)} {
		if err := os.WriteFile(filepath.Join(take, takeOut), []byte(out), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := describeTake(take); got.Out != "" {
			t.Errorf("shown: %q", got.Out)
		}
	}
	write(t, filepath.Join(take, TakeExported), 1)
	if _, err := TakeMarked(take, TakeExported, errNotATake); !errors.Is(err, errNotATake) {
		t.Fatalf("a mark with something in it: %v", err)
	}
}

// The note says all three sizes; one of an older core has two. What does not read, or says nothing, is no note.
func TestATakesSizingNote(t *testing.T) {
	root := t.TempDir()
	staged, err := os.OpenRoot(madeTake(t, root, "staged"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = staged.Close() }()
	size, most := room.Take{MB: 100, Frames: 1300, BesideMB: 200}, room.Take{MB: 3840, Frames: 50_000}
	if pubErr := PublishTake(root, "staged", "take-1000-a", staged, size, errNotATake); pubErr != nil {
		t.Fatal(pubErr)
	}
	take := filepath.Join(root, "take-1000-a")
	if got, ok := ReadTakeSizing(take, most); !ok || got != size {
		t.Fatalf("read back as %+v (%t)", got, ok)
	}
	for body, want := range map[string]room.Take{
		"100 1300\n":         {MB: 100, Frames: 1300},
		"9999 99999 99999\n": {MB: 3840, Frames: 50_000, BesideMB: 7680},
		"100 1300 1 1\n":     {},
		"100\n":              {},
		"100 1300 a lot\n":   {},
		"100 1300 -1\n":      {},
		"0 1300 100\n":       {},
		"":                   {},
	} {
		if writeErr := os.WriteFile(filepath.Join(take, TakeSizingFile), []byte(body), 0o600); writeErr != nil {
			t.Fatal(writeErr)
		}
		if got, ok := ReadTakeSizing(take, most); ok != (want != room.Take{}) || ok && got != want {
			t.Errorf("%q reads as %+v (%t)", body, got, ok)
		}
	}
}

// A take that a call waits for has no name to stop while it records; once nobody writes it or has it open, its name is held for its
// caller, on the device it was recorded on.
func TestAForegroundTakeHoldsItsNameForItsCaller(t *testing.T) {
	root := t.TempDir()
	take := madeTake(t, root, "take-1000-a")
	if _, _, kept := KeptTake(take, errNotATake); kept || count(t, root).Held[0].Out == "" {
		t.Fatal("a background take is named, and is not one that waits for its caller")
	}
	other := madeTake(t, root, "take-1000-b")
	write(t, filepath.Join(other, takeRecorder), 10)
	if _, _, kept := KeptTake(other, errNotATake); kept {
		t.Fatal("a background take whose recorder is gone waits for its device, not for its caller")
	}
	if err := os.RemoveAll(other); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(take, TakeForeground), 0)
	if _, _, kept := KeptTake(take, errNotATake); kept || count(t, root).Held[0].Out != "" {
		t.Fatal("a take that may still get its recorder is its call's")
	}
	write(t, filepath.Join(take, takeRecorder), 10)
	if device, made, kept := KeptTake(take, errNotATake); !kept || device != "d1" || time.Since(made) > time.Minute || count(t, root).Held[0].Out == "" {
		t.Fatalf("its recorder is gone: kept %t on %q", kept, device)
	}
	call, err := os.Open(filepath.Join(take, "identity.json")) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = call.Close() }()
	if lockErr := unix.Flock(int(call.Fd()), unix.LOCK_EX); lockErr != nil {
		t.Fatal(lockErr)
	}
	if _, _, kept := KeptTake(take, errNotATake); kept {
		t.Fatal("a call has it open")
	}
}
