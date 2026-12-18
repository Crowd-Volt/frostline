//go:build linux

package session

// An agent that never runs a tool costs nothing on the box: its session has no keeper process, its end runs no teardown, and a
// connection that died without a word is ended at the next look rather than held for KeepHoldSeconds.

import (
	"bufio"
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// keeperFront is a front that only records each keeper it is asked to start.
func keeperFront(t *testing.T) (front, started string) {
	t.Helper()
	dir := t.TempDir()
	front, started = filepath.Join(dir, "frostline"), filepath.Join(dir, "started")
	if err := os.WriteFile(front, []byte("#!/bin/sh\necho \"$1 $2\" >> "+started+"\n"), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	t.Setenv(PipeEnv, "")
	return front, started
}

// keeperFree reports that no keeper holds session id's keeper lock.
func keeperFree(t *testing.T, store *Store, id ID) bool {
	t.Helper()
	lock, err := store.keeperLock(id)
	if err != nil {
		t.Fatal(err)
	}
	if lock == nil {
		return false
	}
	_ = lock.Close()
	return true
}

func waitForLine(t *testing.T, path, want string) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		data, err := os.ReadFile(path) //nolint:gosec // the test's own file
		if err == nil && strings.Contains(string(data), want) {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("%s: %q, want a line %q", path, data, want)
		}
	}
}

func TestAnUnusedSessionGetsItsKeeperAtItsFirstToolCall(t *testing.T) {
	store := testStore(t)
	front, started := keeperFront(t)
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	if !record.Unused {
		t.Fatalf("a new session is not unused: %+v", record)
	}
	if err = store.StartKeepers(t.Context(), record.ID, front); err != nil {
		t.Fatal(err)
	}
	if _, statErr := os.Stat(started); statErr == nil || !keeperFree(t, store, record.ID) {
		t.Fatal("an unused session's start started a keeper")
	}
	// a reconnect of an unused session leaves it unused
	if again, startErr := store.Start(record.ID, StartOptions{Kind: KindMCP, PID: os.Getpid()}); startErr != nil || !again.Unused {
		t.Fatalf("reconnect %+v %v", again, startErr)
	}
	first, keeperErr, err := store.Use(t.Context(), record.ID, front)
	if err != nil || keeperErr != nil || !first {
		t.Fatalf("first use started no keeper: %v %v %v", first, keeperErr, err)
	}
	waitForLine(t, started, KeeperCommand+" "+string(record.ID))
	if held(t, store, record.ID).Unused {
		t.Fatal("a used session is still marked unused")
	}
	if again, _, err := store.Use(t.Context(), record.ID, front); err != nil || again {
		t.Fatalf("a second use started a keeper again: %v %v", again, err)
	}
	// a used session's reconnect starts its keeper with the connection, as before
	if err := os.Remove(started); err != nil {
		t.Fatal(err)
	}
	if err := store.StartKeepers(t.Context(), record.ID, front); err != nil {
		t.Fatal(err)
	}
	waitForLine(t, started, KeeperCommand+" "+string(record.ID))
}

func TestAnUnusedSessionEndsWithItsConnectionAndStopsNothing(t *testing.T) {
	store := testStore(t)
	_, log := fakeTeardown(t)
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	if ended, leaveErr := store.LeaveUnused(record.ID, os.Getpid()+1); leaveErr != nil || ended || !store.Has(record.ID) {
		t.Fatalf("another connection's leaving ended it: %v %v", ended, leaveErr)
	}
	if ended, leaveErr := store.LeaveUnused(record.ID, os.Getpid()); leaveErr != nil || !ended || store.Has(record.ID) {
		t.Fatalf("not ended: %v %v", ended, leaveErr)
	}
	if _, statErr := os.Stat(filepath.Join(store.Root(), "ids", string(record.ID))); !os.IsNotExist(statErr) {
		t.Fatalf("the anonymous id is still bound: %v", statErr)
	}
	// a used session is its keeper's to end, after its grace
	named, err := store.Start("worked", StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	used(t, store, named.ID)
	if ended, leaveErr := store.LeaveUnused(named.ID, os.Getpid()); leaveErr != nil || ended || !store.Has(named.ID) {
		t.Fatalf("a used session was ended at once: %v %v", ended, leaveErr)
	}
	// an unused session a keeper watches (an older front's) is the keeper's
	watched, err := store.Start("watched", StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	lock, err := store.keeperLock(watched.ID)
	if err != nil || lock == nil {
		t.Fatalf("lock %v", err)
	}
	ended, err := store.LeaveUnused(watched.ID, os.Getpid())
	_ = lock.Close()
	if err != nil || ended || !store.Has(watched.ID) {
		t.Fatalf("a watched session was ended under its keeper: %v %v", ended, err)
	}
	if _, err := os.Stat(log); err == nil {
		t.Fatal("a device was touched")
	}
}

func TestAnUnusedSessionWhoseConnectionDiedIsEndedNotHeld(t *testing.T) {
	store := testStore(t)
	front, started := keeperFront(t)
	teardown, log := fakeTeardown(t)
	stop := connected(t, store, "went", StartOptions{})
	if _, err := store.Update("went", func(r *Record) { r.Unused = true }); err != nil {
		t.Fatal(err)
	}
	stop()
	connected(t, store, "here", StartOptions{})
	if _, err := store.Update("here", func(r *Record) { r.Unused = true }); err != nil {
		t.Fatal(err)
	}
	if n := store.ReviveKeepers(t.Context(), front, "own1"); n != 0 || store.Has("went") || !store.Has("here") {
		t.Fatalf("revived %d; went %v here %v", n, store.Has("went"), store.Has("here"))
	}
	if _, err := os.Stat(started); err == nil {
		t.Fatal("a keeper was started for an unused session")
	}
	stop = connected(t, store, "late", StartOptions{})
	if _, err := store.Update("late", func(r *Record) { r.Unused = true }); err != nil {
		t.Fatal(err)
	}
	stop()
	if ended := expireAll(t, store, teardown); ended != 1 || store.Has("late") || !store.Has("here") {
		t.Fatalf("the daily pass ended %d; late %v here %v", ended, store.Has("late"), store.Has("here"))
	}
	if _, err := os.Stat(log); err == nil {
		t.Fatal("a device was touched")
	}
}

// Something ran in a session whose mark says unused (a claim the core wrote, a device of another name): it is never ended
// without its teardown.
func TestASessionThatClaimedADeviceIsNeverEndedAsUnused(t *testing.T) {
	store := testStore(t)
	front, started := keeperFront(t)
	_, log := fakeTeardown(t)
	for _, id := range []ID{"claimed", "moved"} {
		stop := connected(t, store, id, StartOptions{})
		if _, err := store.Update(id, func(r *Record) {
			r.Unused = true
			if id == "claimed" {
				r.Devices = []Started{{Name: "bar", Ends: EndsSession, Run: "run-1", Created: 1}}
			} else {
				r.Device = "other1"
			}
		}); err != nil {
			t.Fatal(err)
		}
		if ended, err := store.LeaveUnused(id, held(t, store, id).PID); err != nil || ended || !store.Has(id) {
			t.Fatalf("%s ended at its leaving: %v %v", id, ended, err)
		}
		stop()
	}
	if n := store.ReviveKeepers(t.Context(), front, "own1"); n != 2 || !store.Has("claimed") || !store.Has("moved") {
		t.Fatalf("revived %d keepers; claimed %v moved %v", n, store.Has("claimed"), store.Has("moved"))
	}
	waitForLine(t, started, KeeperCommand+" claimed")
	waitForLine(t, started, KeeperCommand+" moved")
	if _, err := os.Stat(log); err == nil {
		t.Fatal("a device was touched before the hold")
	}
}

// A record that cannot be marked used refuses the call: an unused record would be ended without a teardown.
func TestAUseThatCannotWriteRefuses(t *testing.T) {
	store := testStore(t)
	front, started := keeperFront(t)
	if _, err := store.Start("ro1", StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	// the write's temporary file is a folder: the record cannot be written
	if err := os.Mkdir(filepath.Join(store.Root(), ".ro1."+strconv.Itoa(os.Getpid())+".tmp"), 0o700); err != nil {
		t.Fatal(err)
	}
	if first, _, err := store.Use(t.Context(), "ro1", front); err == nil || first || !held(t, store, "ro1").Unused {
		t.Fatalf("a use that could not write: %v %v", first, err)
	}
	if _, err := os.Stat(started); err == nil {
		t.Fatal("a keeper was started for a record that stayed unused")
	}
}

// A launch marks used every session it starts something of, in whichever folder of the account it is: its caller, the a-ID's
// session and a session whose device it is. A session that only names the device is left unused.
func TestALaunchMarksItsSessionsUsed(t *testing.T) {
	store := testStore(t)
	scoped := store.in(store.Root() + "/scopes/token-1")
	for _, start := range []struct {
		store *Store
		id    ID
		named string
	}{{store, "caller1", ""}, {scoped, "byname1", ""}, {store, "moved1", ""}, {store, "names1", "dev-x"}, {store, "other1", ""}} {
		if _, err := start.store.Start(start.id, StartOptions{Kind: KindMCP, PID: os.Getpid(), Named: start.named}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.Update("moved1", func(r *Record) { r.Device = "dev-x" }); err != nil {
		t.Fatal(err)
	}
	if err := store.MarkUsed("a-byname1", "caller1"); err != nil {
		t.Fatal(err)
	}
	if err := store.MarkUsed("dev-x", ""); err != nil {
		t.Fatal(err)
	}
	for _, want := range []struct {
		id     ID
		unused bool
	}{{"caller1", false}, {"moved1", false}, {"names1", true}, {"other1", true}} {
		if got := held(t, store, want.id).Unused; got != want.unused {
			t.Errorf("%s unused = %v, want %v", want.id, got, want.unused)
		}
	}
	if record := scoped.Read("byname1"); record == nil || record.Unused {
		t.Errorf("the a-ID's session in its scope: %+v", record)
	}
}

// An agent's launch for a session that has no record is refused: the device would be no session's and nothing would stop it.
// A nil book (no state folder) marks nothing.
func TestALaunchForASessionWithNoRecordIsRefused(t *testing.T) {
	store := testStore(t)
	if err := store.MarkUsed("a-gone1", "gone1"); err == nil || !strings.Contains(err.Error(), "agent session gone1 has no record") {
		t.Fatalf("mark of a session with no record: %v", err)
	}
	// an a-ID with no record and no unused end behind it (a script's FROSTLINE_SESSION, a session that ended long ago) launches
	// as a person's device does
	if err := store.MarkUsed("a-gone1", ""); err != nil {
		t.Fatalf("a person's launch of an a-ID with no record: %v", err)
	}
	if err := store.MarkUsed("b", ""); err != nil {
		t.Fatalf("a person's launch of a device of its own name: %v", err)
	}
	// a stale id on a person's call still marks the device's own session
	if _, err := store.Start("y1", StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	if err := store.MarkUsed("a-y1", "gone1"); err == nil || held(t, store, "y1").Unused {
		t.Fatalf("a launch of a-y1 with a stale caller: %v, y1 %+v", err, held(t, store, "y1"))
	}
	var none *Store // a store that could not be opened: an agent's launch is refused (Caller.MarkUsed), a person's goes on
	if err := none.MarkUsed("a-x1", "x1"); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("a nil book: %v, want ErrUnreadable", err)
	}
}

// A person's up of a-ID racing the connection's unused end: either the end won (the record is gone and the launch is refused) or
// the mark did (the record stays, used); never a launched device with no record.
func TestALaunchAndAnUnusedEndNeverBothWin(t *testing.T) {
	store := testStore(t)
	for i := range 200 {
		id := ID("race" + strconv.Itoa(i))
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
			t.Fatal(err)
		}
		var ended bool
		var leaveErr error
		left := make(chan struct{})
		go func() {
			defer close(left)
			ended, leaveErr = store.LeaveUnused(id, os.Getpid())
		}()
		markErr := store.MarkUsed(DeviceOf(id), "")
		<-left
		if leaveErr != nil {
			t.Fatal(leaveErr)
		}
		record := store.Read(id)
		switch {
		case ended && (!errors.Is(markErr, ErrSessionEnded) || store.Has(id)):
			t.Fatalf("%s ended, and its launch was told %v", id, markErr)
		case !ended && (markErr != nil || record == nil || record.Unused):
			t.Fatalf("%s kept, launch %v, record %+v", id, markErr, record)
		}
	}
}

// A stop (SIGTERM from a supervisor, SIGHUP from a closed terminal) runs the same end as a closed input: an unused session is
// ended, and one the core marked used gets its keeper, which ends it after its grace instead of a KeepHoldSeconds hold.
func TestAStoppedConnectionLeavesAsAClosedOneDoes(t *testing.T) {
	front, started := keeperFront(t)
	run := func(store *Store, record *Record, stop syscall.Signal) {
		t.Helper()
		connection := &Connection{Store: store, Record: record, Stderr: io.Discard, Client: front}
		serving := make(chan struct{})
		done := make(chan error, 1)
		go func() {
			done <- connection.Run(t.Context(), os.Getpid(), func(ctx context.Context) error {
				close(serving)
				<-ctx.Done() // a server whose input stays open (the client signals instead of closing)
				return ctx.Err()
			})
		}()
		<-serving
		if err := syscall.Kill(os.Getpid(), stop); err != nil {
			t.Fatal(err)
		}
		select {
		case <-done:
		case <-time.After(10 * time.Second):
			t.Fatalf("%v did not end the connection", stop)
		}
	}
	store := testStore(t)
	unused, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	run(store, unused, syscall.SIGTERM)
	if store.Has(unused.ID) {
		t.Fatalf("SIGTERM left unused session %s held", unused.ID)
	}
	marked, err := store.Start("hup1", StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	if err = store.MarkUsed("a-hup1", ""); err != nil {
		t.Fatal(err)
	}
	hangup := syscall.SIGHUP
	if signal.Ignored(hangup) { // started under nohup: Run leaves SIGHUP ignored, as it should
		hangup = syscall.SIGINT
	}
	run(store, marked, hangup)
	if left := held(t, store, "hup1"); left.LeftAt == nil || left.LeftPID != os.Getpid() {
		t.Fatalf("SIGHUP did not mark hup1 left: %+v", held(t, store, "hup1"))
	}
	waitForLine(t, started, KeeperCommand+" hup1")
}

// A launch of an a-ID just after its session ended unused would start a device nothing stops: refused, whoever asks, for
// endedHold; then the a-ID launches as any device of a person's, and the next expire pass drops the mark.
func TestALaunchJustAfterAnUnusedEndIsRefused(t *testing.T) {
	store := testStore(t)
	if _, err := store.Start("end1", StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	if ended, err := store.LeaveUnused("end1", os.Getpid()); err != nil || !ended {
		t.Fatalf("leave: %v %v", ended, err)
	}
	if err := store.MarkUsed("a-end1", ""); err == nil || !errors.Is(err, ErrSessionEnded) || !strings.Contains(err.Error(), "agent session end1 ended ") || strings.Contains(err.Error(), "\n") {
		t.Fatalf("a launch of a-end1 just after its unused end: %v", err)
	}
	if err := store.MarkUsed("a-end1", "end1"); !errors.Is(err, ErrSessionEnded) {
		t.Fatalf("the session's own launch just after its unused end: %v", err)
	}
	after(store, endedHold+time.Second)
	if err := store.MarkUsed("a-end1", ""); err != nil {
		t.Fatalf("a launch of a-end1 long after its end: %v", err)
	}
	expireAll(t, store, Teardown{})
	if _, err := os.Stat(store.endedPath("end1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the expire pass kept an old mark: %v", err)
	}
}

// An anonymous session's id is one no person can name in an up: its unused end leaves no mark.
func TestAnAnonymousUnusedEndLeavesNoMark(t *testing.T) {
	store := testStore(t)
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	if ended, leaveErr := store.LeaveUnused(record.ID, os.Getpid()); leaveErr != nil || !ended {
		t.Fatalf("leave: %v %v", ended, leaveErr)
	}
	if _, statErr := os.Stat(store.endedPath(record.ID)); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("an anonymous end left a mark: %v", statErr)
	}
}

// A FIFO where a mark goes blocks neither a launch (it is no mark) nor an end (whose whole mark replaces it), nor the expire pass.
func TestAMarkThatIsNoFileIsNoMark(t *testing.T) {
	store := testStore(t)
	for _, id := range []ID{"fifo1", "fifo2"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
			t.Fatal(err)
		}
		if err := syscall.Mkfifo(store.endedPath(id), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	done := make(chan error, 1)
	go func() {
		if err := store.MarkUsed("a-fifo2", ""); err != nil { // fifo2's record stands: marked, the FIFO never read
			done <- err
			return
		}
		if _, err := store.LeaveUnused("fifo1", os.Getpid()); err != nil {
			done <- err
			return
		}
		refused := store.MarkUsed("a-fifo1", "")
		store.dropEndedMarks() // fifo2's FIFO is no mark: dropped; fifo1's mark is fresh: kept
		done <- refused
	}()
	select {
	case err := <-done:
		if !errors.Is(err, ErrSessionEnded) {
			t.Fatalf("a launch after an end over a FIFO mark: %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("a FIFO mark blocked the expire pass, the end or the launch")
	}
	if _, err := os.Lstat(store.endedPath("fifo2")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the expire pass kept a FIFO at a mark: %v", err)
	}
	if _, fresh := store.endedAgo("fifo1"); !fresh {
		t.Fatal("the expire pass dropped fifo1's fresh mark")
	}
}

// The expire pass never removes a mark an unused end is writing: a mark is renamed into place whole, so every mark a reader sees
// is complete, and a fresh one is kept.
func TestTheExpirePassNeverRemovesAMarkMidWrite(t *testing.T) {
	store := testStore(t)
	if err := store.ensureRoot(); err != nil {
		t.Fatal(err)
	}
	stopDrops := make(chan struct{})
	dropped := make(chan struct{})
	go func() {
		defer close(dropped)
		for {
			select {
			case <-stopDrops:
				return
			default:
				store.dropEndedMarks()
			}
		}
	}()
	defer func() { close(stopDrops); <-dropped }()
	for i := range 2000 {
		store.markEnded("mid1")
		if _, fresh := store.endedAgo("mid1"); !fresh {
			t.Fatalf("round %d: the mark just written is gone or half written", i)
		}
	}
}

// A hard link at the mark (a file of the account's own linked there) is replaced, never written through.
func TestAHardLinkAtTheMarkIsNotWrittenThrough(t *testing.T) {
	store := testStore(t)
	if err := store.ensureRoot(); err != nil {
		t.Fatal(err)
	}
	victim := filepath.Join(store.root, "victim")
	if err := os.WriteFile(victim, []byte("kept"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(victim, store.endedPath("link1")); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("link1", StartOptions{Kind: KindMCP, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	if ended, err := store.LeaveUnused("link1", os.Getpid()); err != nil || !ended {
		t.Fatalf("leave: %v %v", ended, err)
	}
	if data, err := os.ReadFile(victim); err != nil || string(data) != "kept" { //nolint:gosec // the test's own file
		t.Fatalf("the linked file is now %q (%v)", data, err)
	}
	if err := store.MarkUsed("a-link1", ""); !errors.Is(err, ErrSessionEnded) {
		t.Fatalf("the mark that replaced the link does not refuse: %v", err)
	}
}

// secondSignalEnv runs TestASecondSignalStopsAtOnce's helper: a connection whose server never ends.
const secondSignalEnv = "FROSTLINE_TEST_SECOND_SIGNAL"

// A second stop signal while the connection waits for its server ends the process at once, not after stopGrace.
func TestASecondSignalStopsAtOnce(t *testing.T) {
	if os.Getenv(secondSignalEnv) != "" {
		store := testStore(t)
		record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: os.Getpid()})
		if err != nil {
			t.Fatal(err)
		}
		connection := &Connection{Store: store, Record: record, Stderr: io.Discard}
		_ = connection.Run(context.Background(), os.Getpid(), func(context.Context) error {
			_, _ = os.Stdout.WriteString("serving\n")
			select {} // a server that does not see the stop
		})
		return
	}
	helper := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestASecondSignalStopsAtOnce$", "-test.count=1") //nolint:gosec // this test binary
	helper.Env = append(os.Environ(), secondSignalEnv+"=1")
	out, err := helper.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = helper.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = helper.Process.Kill(); _ = helper.Wait() }() // the helper this test started, by its own handle
	lines := bufio.NewScanner(out)
	for lines.Scan() && !strings.Contains(lines.Text(), "serving") {
	}
	_ = helper.Process.Signal(syscall.SIGTERM)
	time.Sleep(100 * time.Millisecond)
	start := time.Now()
	_ = helper.Process.Signal(syscall.SIGTERM)
	exited := make(chan error, 1)
	go func() { exited <- helper.Wait() }()
	select {
	case err = <-exited:
		var exit *exec.ExitError
		status, isStatus := syscall.WaitStatus(0), false
		if errors.As(err, &exit) {
			status, isStatus = exit.Sys().(syscall.WaitStatus)
		}
		if !isStatus || !status.Signaled() || status.Signal() != syscall.SIGTERM {
			t.Fatalf("the helper ended with %v, not by the second SIGTERM", err)
		}
		if waited := time.Since(start); waited > stopGrace/2 {
			t.Fatalf("the second SIGTERM took %v", waited)
		}
	case <-time.After(stopGrace + 5*time.Second):
		t.Fatal("the second SIGTERM did not end the helper")
	}
}
