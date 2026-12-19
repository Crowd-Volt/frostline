package hostfacts

import (
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
)

// realLimitsEnv=1 and exactly realLimitsRun mark the child TestTheRealFreezeAndHostedLimits starts: only that run keeps the
// product's own freeze bound.
const (
	realLimitsEnv = "FROSTLINE_TEST_REAL_LIMITS"
	realLimitsRun = "-test.run=^TestTheRealFreezeAndHostedLimits$"
)

// TestMain gives the fake kernel (fakeUnitAt) as long as it needs to report a freeze. It is a goroutine of this process, and a
// loaded runner can stall the whole process past the product's 1 s, while the real kernel reports a freeze whatever this process
// is doing (12-09: "did not report frozen 1" in a full check under -race). The fake observer's mailbox says the same for hosted
// questions in newMailbox. TestTheRealFreezeAndHostedLimits holds the product to both bounds.
//
// A caller's own FROSTLINE_TEST_REAL_LIMITS is not that child: it is cleared, so every other run keeps the raised bound and the
// real-limits test still starts its child.
func TestMain(m *testing.M) {
	if os.Getenv(realLimitsEnv) != "1" || !slices.Contains(os.Args[1:], realLimitsRun) {
		os.Unsetenv(realLimitsEnv) //nolint:errcheck,gosec // a caller's value is not the real-limits child
		forkFreezeWait = 30 * time.Second
	}
	os.Exit(m.Run())
}

// fakeUnit is a cgroup folder whose cgroup.events follows its cgroup.freeze, as the kernel's does (written in place: waits on it
// watch the file). A unit holding a file named kernelSilent keeps the cgroup.events its test left (a kernel that has not answered).
func fakeUnit(t *testing.T, procs string) string {
	t.Helper()
	return fakeUnitAt(t, t.TempDir(), procs)
}

func fakeUnitAt(t *testing.T, unit, procs string) string {
	t.Helper()
	if err := os.MkdirAll(unit, 0o700); err != nil {
		t.Fatal(err)
	}
	for name, body := range map[string]string{"cgroup.procs": procs, "cgroup.freeze": "0", "cgroup.events": "populated 1\nfrozen 0\n"} {
		if err := os.WriteFile(filepath.Join(unit, name), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Go(func() {
		for {
			select {
			case <-stop:
				return
			case <-time.After(time.Millisecond):
			}
			if !fakeKernelReport(unit) {
				return
			}
		}
	})
	t.Cleanup(func() { close(stop); wg.Wait() })
	return unit
}

// kernelSilent, in a fakeUnit's folder, stops its fake kernel: it answers with kernelSilent+".ack" and writes nothing after.
const kernelSilent = "fake.kernel-silent"

// fakeKernelReport writes unit's cgroup.events from its cgroup.freeze; false, after its ack, once the unit is kernelSilent.
func fakeKernelReport(unit string) bool {
	if _, err := os.Stat(filepath.Join(unit, kernelSilent)); err == nil {
		_ = os.WriteFile(filepath.Join(unit, kernelSilent+".ack"), nil, 0o600)
		return false
	}
	if v, err := os.ReadFile(filepath.Join(unit, "cgroup.freeze")); err == nil { //nolint:gosec // a test's own temp file
		_ = os.WriteFile(filepath.Join(unit, "cgroup.events"), []byte("populated 1\nfrozen "+strings.TrimSpace(string(v))+"\n"), 0o600)
	}
	return true
}

// silenceKernel stops unit's fake kernel (its last write has landed once it acks) and leaves its cgroup.events reading events,
// or gone when events is empty.
func silenceKernel(t *testing.T, unit, events string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(unit, kernelSilent), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	for end := time.Now().Add(10 * time.Second); ; time.Sleep(time.Millisecond) { // a deadline, not a count: the ack comes at its next tick
		if _, err := os.Stat(filepath.Join(unit, kernelSilent+".ack")); err == nil {
			break
		}
		if time.Now().After(end) {
			t.Fatal("the fake kernel did not stop")
		}
	}
	path := filepath.Join(unit, "cgroup.events")
	if events == "" {
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		return
	}
	if err := os.WriteFile(path, []byte(events), 0o600); err != nil {
		t.Fatal(err)
	}
}

func freezeValue(t *testing.T, unit string) string {
	t.Helper()
	v, err := os.ReadFile(filepath.Join(unit, "cgroup.freeze")) //nolint:gosec // a test's own temp file
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSpace(string(v))
}

// The live home is read through a pinned root of one of the unit's own processes, on a tmpfs, through no link, never a path a
// caller names.
func TestLiveHomeIsReadThroughAPinnedRootOfAUnitProcess(t *testing.T) {
	prefix, err := os.MkdirTemp("/dev/shm", "fl-fork-")
	if err != nil {
		t.Skip("no tmpfs at /dev/shm")
	}
	t.Cleanup(func() { _ = os.RemoveAll(prefix) })
	if err = os.MkdirAll(filepath.Join(prefix, "Users", "runner"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(prefix, "Users", "runner", "mark"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	f := ForkSource{roots: burstRoots{proc: "/proc"}, UID: uint32(os.Getuid())} //nolint:gosec // a uid
	self := strconv.Itoa(os.Getpid())
	home, err := f.liveHome(fakeUnit(t, "1\n"+self+"\n"), model.NewGuestPath(prefix))
	if err != nil {
		t.Fatal(err)
	}
	through := "/proc/self/fd/" + strconv.Itoa(int(home.Fd())) + "/."
	if b, readErr := os.ReadFile(filepath.Join(through, "mark")); readErr != nil || string(b) != "x" { //nolint:gosec // a test's own temp file
		t.Fatalf("read through the pinned home: %q %v", b, readErr)
	}
	_ = home.Close()
	disk := t.TempDir()
	var fs unix.Statfs_t
	if unix.Statfs(disk, &fs) == nil && fs.Type != unix.TMPFS_MAGIC {
		_ = os.MkdirAll(filepath.Join(disk, "Users", "runner"), 0o700)
		if _, err = f.liveHome(fakeUnit(t, self+"\n"), model.NewGuestPath(disk)); err == nil {
			t.Error("a home that is not a tmpfs was read")
		}
	}
	link, err := os.MkdirTemp("/dev/shm", "fl-fork-link-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(link) })
	if err := os.Symlink(filepath.Join(prefix, "Users"), filepath.Join(link, "Users")); err != nil {
		t.Fatal(err)
	}
	if _, err := f.liveHome(fakeUnit(t, self+"\n"), model.NewGuestPath(link)); err == nil {
		t.Error("a home reached through a link the device made was read")
	}
	for _, bad := range []string{"relative/p", prefix + "/../" + filepath.Base(prefix)} {
		if _, err := f.liveHome(fakeUnit(t, self+"\n"), model.NewGuestPath(bad)); err == nil {
			t.Errorf("prefix %q gave a home", bad)
		}
	}
	if _, err := f.liveHome(fakeUnit(t, "1\n"), model.NewGuestPath(prefix)); err == nil {
		t.Error("a unit with no process of its own gave a home")
	}
	if _, err := f.liveHome(filepath.Join(t.TempDir(), "gone"), model.NewGuestPath(prefix)); err == nil {
		t.Error("a unit that is gone gave a home")
	}
}

// A hold thaws at its first Release, and by itself at its bound: then the copy under it is torn.
func TestAHoldIsAlwaysThawed(t *testing.T) {
	unit := fakeUnit(t, "")
	start := func(bound time.Duration) *held {
		h := &held{unit: unit, started: time.Now(), bg: t.Context()}
		if err := freezeUnit(unit, true); err != nil {
			t.Fatal(err)
		}
		h.timer = time.AfterFunc(bound, h.expire)
		return h
	}
	h := start(time.Hour)
	if freezeValue(t, unit) != "1" {
		t.Fatal("not frozen")
	}
	if _, intact, err := h.Release(); err != nil || !intact || freezeValue(t, unit) != "0" {
		t.Fatalf("release: intact %v err %v freeze %s", intact, err, freezeValue(t, unit))
	}
	if _, intact, _ := h.Release(); !intact {
		t.Fatal("a second release changed the answer")
	}
	h = start(20 * time.Millisecond)
	// The 30 s only bounds a hang, as forkFreezeWait does in this package's tests: the watchdog thaws from a timer goroutine, and
	// a check runner that stalled it (or its write) past the old 2 s failed a thaw that came late, not one that never came (12-10).
	deadline := time.Now().Add(30 * time.Second)
	for freezeValue(t, unit) != "0" && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	if freezeValue(t, unit) != "0" {
		t.Fatal("the watchdog did not thaw the unit")
	}
	if _, intact, _ := h.Release(); intact {
		t.Fatal("a copy under an expired hold was reported intact")
	}
}

// A fork ends with a script run that is running: its record names it, its lock is held, its session is the caller's; the
// channel closes when the run's process exits.
func TestRunEndWaitsForTheRunsProcess(t *testing.T) {
	state := t.TempDir()
	child := exec.CommandContext(t.Context(), "sleep", "60")
	if err := child.Start(); err != nil {
		t.Skip("no sleep")
	}
	t.Cleanup(func() { _ = child.Process.Kill(); _ = child.Wait() })
	record := func(key, run, session string, pid int) {
		body := `{"run_id": "` + run + `", "pid": ` + strconv.Itoa(pid) + `, "started": 1, "session": "` + session + `"}`
		if err := os.WriteFile(filepath.Join(state, "run-dev-"+key+".json"), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	hold := func(key string) {
		fd, err := unix.Open(filepath.Join(state, "run-dev-"+key+".lock"), unix.O_RDWR|unix.O_CREAT|unix.O_CLOEXEC, 0o600)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = unix.Close(fd) })
		if err := unix.Flock(fd, unix.LOCK_EX); err != nil {
			t.Fatal(err)
		}
	}
	record("a-x-1", "r-live", "sess1", child.Process.Pid)
	hold("a-x-1")
	record("b-2", "r-over", "sess1", child.Process.Pid)      // its lock is not held: the run is over
	f := &ForkSource{State: state, UID: uint32(os.Getuid())} //nolint:gosec // a uid
	for run, session := range map[string]string{"r-over": "sess1", "r-live": "sess2", "r-none": "sess1"} {
		if _, err := f.RunEnd(t.Context(), run, session); err == nil {
			t.Errorf("RunEnd(%s, %s) found a running run", run, session)
		}
	}
	ended, err := f.RunEnd(t.Context(), "r-live", "sess1")
	if err != nil {
		t.Fatal(err)
	}
	select {
	case <-ended:
		t.Fatal("ended while the run's process lives")
	case <-time.After(50 * time.Millisecond):
	}
	_ = child.Process.Kill()
	_ = child.Wait()
	select {
	case <-ended:
	case <-time.After(5 * time.Second):
		t.Fatal("the run's end was not seen")
	}
}

// A hold is noted before the unit is frozen and the note goes only with the thaw: a core that ends during the hold leaves it.
func TestAHoldIsNotedUntilItsThaw(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	unit, state := fakeUnit(t, ""), t.TempDir()
	note, err := writeHoldNote(state, uid, unit, systemdRunning)
	if err != nil {
		t.Fatal(err)
	}
	h := &held{unit: unit, note: note, state: state, uid: uid, started: time.Now(), bg: t.Context()}
	if err := freezeUnit(unit, true); err != nil {
		t.Fatal(err)
	}
	h.timer = time.AfterFunc(time.Hour, h.expire)
	path := filepath.Join(state, forkHoldsDir, note)
	if _, err := os.Stat(path); err != nil {
		t.Fatalf("no note while frozen: %v", err)
	}
	if _, _, err := h.Release(); err != nil || freezeValue(t, unit) != "0" {
		t.Fatalf("release: %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("the note outlived the thaw: %v", err)
	}
}

// SEC-2028 F2, REVIEW-2028b G4: a core that starts thaws each unit an earlier core's hold noted (that core was killed mid-copy),
// and only that: not a unit whose cgroup is another than the one noted, not one systemd froze since the hold, not one this core's
// own live hold noted. It removes only notes; anything else in the folder stays, and a folder that is a link is not followed.
// REVIEW-2028b H2: systemd's "frozen" is the hold's own when systemd showed the hold's freeze (refl), or when the hold was not
// asked before its core ended (unasked): both are thawed; only a unit systemd did not show held, and says frozen now, is left.
func TestRecoverThawsWhatAnEarlierCoreLeftFrozen(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	cgroup, state := t.TempDir(), t.TempDir()
	f := &ForkSource{State: state, UID: uid, roots: burstRoots{cgroup: cgroup}, freezerState: func(unit string) string {
		if unit == "ios-linux-app-h85-I-sysd.service" || unit == "ios-linux-app-h85-I-refl.service" || unit == "ios-linux-app-h85-I-unasked.service" {
			return "frozen"
		}
		return systemdRunning
	}}
	units := map[string]string{}
	for _, name := range []string{"a", "b", "swap", "sysd", "refl", "unasked"} {
		units[name] = fakeUnitAt(t, f.appSlice("ios-linux-app-h85-I-"+name+".service"), "")
	}
	notes := map[string]string{}
	for name, unit := range units {
		note, err := writeHoldNote(state, uid, unit, systemdRunning)
		if err != nil {
			t.Fatal(err)
		}
		notes[name] = note
		if err := freezeUnit(unit, true); err != nil {
			t.Fatal(err)
		}
		if name != "unasked" {
			markHoldNote(state, uid, note, name == "refl")
		}
	}
	goneUnit := f.appSlice("ios-linux-app-h85-I-gone.service") // a plain folder: no fake kernel writes into it while it goes
	if mkErr := os.MkdirAll(goneUnit, 0o700); mkErr != nil {
		t.Fatal(mkErr)
	}
	gone, err := writeHoldNote(state, uid, goneUnit, systemdRunning)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.RemoveAll(f.appSlice("ios-linux-app-h85-I-gone.service")); err != nil {
		t.Fatal(err)
	}
	// the swap unit's folder is another cgroup now (same name, new inode): its note is not this one's
	if err = os.Rename(units["swap"], units["swap"]+".old"); err != nil { // kept, so its inode cannot be the new folder's
		t.Fatal(err)
	}
	units["swap"] = fakeUnitAt(t, units["swap"], "")
	if err = freezeUnit(units["swap"], true); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(state, forkHoldsDir)
	if err = os.WriteFile(filepath.Join(dir, "not-a-note.txt"), []byte("mine"), 0o600); err != nil {
		t.Fatal(err)
	}
	// b's note is this core's own live hold's (written after it began), every other an earlier core's: each note's time is set
	// from born, so how long the notes took to write decides nothing (12-04: over 1 s on a check runner, and b was thawed)
	f.born = time.Now()
	for _, name := range append(slices.Collect(maps.Values(notes)), gone) {
		at := f.born.Add(-time.Minute)
		if name == notes["b"] {
			at = f.born.Add(time.Minute)
		}
		if err = os.Chtimes(filepath.Join(dir, name), at, at); err != nil {
			t.Fatal(err)
		}
	}
	n, err := f.Recover(t.Context())
	if err != nil || n != 3 {
		t.Fatalf("Recover = %d, %v", n, err)
	}
	for name, want := range map[string]string{"a": "0", "b": "1", "swap": "1", "sysd": "1", "refl": "0", "unasked": "0"} {
		if got := freezeValue(t, units[name]); got != want {
			t.Errorf("unit %s: freeze %s, want %s", name, got, want)
		}
	}
	left, _ := os.ReadDir(dir)
	var names []string
	for _, e := range left {
		names = append(names, e.Name())
	}
	slices.Sort(names)
	if want := []string{notes["b"], "not-a-note.txt"}; !slices.Equal(names, want) {
		t.Fatalf("left %v, want %v", names, want)
	}
	// a notes folder that is a link is not followed
	other := t.TempDir()
	if err = os.Chmod(other, 0o700); err != nil { //nolint:gosec // a private folder of the account's (0700): only the link may refuse it
		t.Fatal(err)
	}
	linked := &ForkSource{State: t.TempDir(), UID: uid, roots: f.roots, born: time.Now()}
	if err := os.Symlink(other, filepath.Join(linked.State, forkHoldsDir)); err != nil {
		t.Fatal(err)
	}
	if _, err := linked.Recover(t.Context()); err == nil {
		t.Fatal("a linked notes folder was read")
	}
	if _, err := writeHoldNote(linked.State, uid, units["a"], systemdRunning); err == nil {
		t.Fatal("a note was written through a link")
	}
}

// SEC-2028 F5: the unit is the session record's, written by the supervisor; a name that is not a launch unit's is refused.
func TestTheHeldUnitIsTheSessionRecords(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	f := &ForkSource{UID: uid, roots: burstRoots{cgroup: t.TempDir()}}
	unit := fakeUnitAt(t, f.appSlice("ios-linux-app-h85-I-a.service"), "")
	if dir, err := f.unitDir(&ControlSession{Unit: "ios-linux-app-h85-I-a"}); err != nil || dir != unit {
		t.Fatalf("unitDir = %q, %v", dir, err)
	}
	for _, bad := range []string{"", "ios-linux-app-h85-I-a.service", "../ios-linux-app-x", "ios-linux-app-..", "other", "ios-linux-app-h85-I-b"} {
		if dir, err := f.unitDir(&ControlSession{Unit: bad}); err == nil {
			t.Errorf("unitDir(%q) = %q", bad, dir)
		}
	}
}

// REVIEW-2028b H2: a hold notes systemd's FreezerState before it freezes, refuses a unit systemd holds, and records during the hold
// whether systemd shows the hold's own freeze; an answer that comes after the hold ended is not recorded, and makes no note.
func TestAHoldNotesWhatSystemdSays(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	state := t.TempDir()
	says := systemdRunning
	f := &ForkSource{State: state, UID: uid, roots: burstRoots{cgroup: t.TempDir()}, freezerState: func(string) string { return says }}
	unit := fakeUnitAt(t, f.appSlice("ios-linux-app-h85-I-n.service"), "")
	note, err := writeHoldNote(state, uid, unit, f.systemdState(t.Context(), filepath.Base(unit)))
	if err != nil {
		t.Fatal(err)
	}
	dir, err := holdNotes(state, uid, false)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	if got, ok := readHoldNote(dir, note, uid); !ok || got.systemd != systemdRunning || got.reflects != nil {
		t.Fatalf("the note before the hold is asked: %+v %v", got, ok)
	}
	h := &held{unit: unit, note: note, state: state, uid: uid, started: time.Now(), bg: t.Context()}
	says = "frozen" // a systemd that shows a raw freeze
	h.noteReflects(f)
	if got, ok := readHoldNote(dir, note, uid); !ok || got.reflects == nil || !*got.reflects || got.systemdFrozeSince("frozen") {
		t.Fatalf("a systemd that showed the hold: %+v %v", got, ok)
	}
	says = systemdRunning
	h.noteReflects(f)
	if got, _ := readHoldNote(dir, note, uid); got.reflects == nil || *got.reflects || !got.systemdFrozeSince("frozen") || got.systemdFrozeSince(systemdRunning) {
		t.Fatalf("a systemd that did not show the hold: %+v", got)
	}
	h.done = true
	dropHoldNote(state, uid, note)
	h.noteReflects(f)
	if _, err := os.Stat(filepath.Join(state, forkHoldsDir, note)); !os.IsNotExist(err) {
		t.Fatalf("an answer after the hold made a note: %v", err)
	}
	for _, bad := range []string{`{"unit":"%s","cgroup_ino":7}`, `{"unit":"%s","cgroup_ino":7,"systemd":"frozen"}`} {
		name := filepath.Base(unit) + ".1"
		if err := os.WriteFile(filepath.Join(state, forkHoldsDir, name), fmt.Appendf(nil, bad, filepath.Base(unit)), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, ok := readHoldNote(dir, name, uid); ok {
			t.Errorf("a note with no systemd state, or a frozen one, was read as a hold's: %s", bad)
		}
	}
}
