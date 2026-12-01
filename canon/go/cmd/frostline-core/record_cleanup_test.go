package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/principal"
	"frostline/schema"
)

func TestRecordingSweepLeavesPinnedWorkerUntouched(t *testing.T) {
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	caller := principal.Principal{Account: "alice", UID: 1000}
	path, yes := "/caller/take", true
	d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil || d == nil {
		t.Fatalf("open test take: %v", err)
	}
	private := d.path
	pinned, err := d.take.Open("worker.lock")
	must(t, err)
	t.Cleanup(func() { _ = pinned.Close() })
	must(t, syscall.Flock(int(pinned.Fd()), syscall.LOCK_SH))
	d.Close()
	clearRecordSession(t, state)
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(private); statErr != nil {
		t.Fatalf("pinned worker lost its take: %v", statErr)
	}
	for _, name := range []string{"cancelled", "output/stop"} {
		if _, statErr := os.Stat(filepath.Join(private, name)); !errors.Is(statErr, os.ErrNotExist) {
			t.Fatalf("pinned worker was modified: %s: %v", name, statErr)
		}
	}
	must(t, pinned.Close())
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(private); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("released take survived: %v", statErr)
	}
}

func TestRetiredTakeIsCountedAndRestartableWithoutIdentity(t *testing.T) {
	state := t.TempDir()
	base := filepath.Join(state, "core-io")
	path := filepath.Join(base, "cleanup-take-1000-example")
	must(t, os.MkdirAll(path, 0o700))
	must(t, os.WriteFile(filepath.Join(path, "partial"), []byte("retained"), 0o600))
	charges, err := recordingUsage(t.Context(), state, 1000, 4096)
	must(t, err)
	if charges.owner.bytes == 0 || charges.owner != charges.complete {
		t.Fatalf("partial cleanup not accounted: %+v", charges)
	}
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(path); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("restart did not finish deleting retired take: %v", statErr)
	}
}

func TestAdmissionCannotSweepOtherAccountWithUnknownSession(t *testing.T) {
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	alice := principal.Principal{Account: "alice", UID: 1000}
	path, yes := "/caller/take", true
	d, err := openRecordDirectory(state, alice, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil || d == nil {
		t.Fatalf("open test take: %v", err)
	}
	private := d.path
	d.Close()
	seedSession(t, sessionsOf(state).(*sqlite.Store), "dev", []byte("{}")) //nolint:forcetypeassert // the fixture's store: a record that names no session
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: 128 << 30, inodes: 1_000_000}, 4096, nil
	}}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if sweepErr := sweepRecordings(ctx, state, sessionsOf(state)); !errors.Is(sweepErr, context.Canceled) {
		t.Fatalf("cancelled sweep continued: %v", sweepErr)
	}
	hold := take(t)(b.reserve(t.Context(), state, "bob", 1001, 512, -1))
	defer b.release(hold)
	_, err = os.Stat(private)
	must(t, err)
}

func TestRecordingStartupReapsDeadSessionsAndOldBoots(t *testing.T) {
	for _, stale := range []string{"prior-boot", "prior-session", "gone-session", "orphan", "live-complete"} {
		t.Run(stale, func(t *testing.T) {
			state := t.TempDir()
			scope := writeRecordSessionFixture(t, state)
			switch stale {
			case "prior-boot":
				scope.BootID = "previous-boot"
			case "prior-session":
				scope.SessionID = "previous-session"
			case "gone-session":
				clearRecordSession(t, state)
			}
			caller := principal.Principal{Account: "alice", UID: 1000}
			path, yes := "/caller/take", true
			d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
			must(t, err)
			if stale != "orphan" {
				must(t, d.take.WriteFile("output/recording-complete.json", []byte("{}"), 0o600))
			}
			private := d.path
			d.Close()
			must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
			_, statErr := os.Stat(private)
			if stale == "live-complete" || stale == "orphan" {
				must(t, statErr)
			} else if !errors.Is(statErr, os.ErrNotExist) {
				t.Fatalf("stale take was not collected: %v", statErr)
			}
		})
	}
}

func TestAdmissionSamplesFreeSpaceAfterTakeExport(t *testing.T) {
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	caller := principal.Principal{Account: "alice", UID: 1000}
	path, yes := "/caller/take", true
	d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil || d == nil {
		t.Fatalf("open test take: %v", err)
	}
	defer d.Close()
	probes := 0
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		probes++
		if probes == 1 {
			// Simulate completion just after the old free-space sample.
			must(t, d.markExported())
			return archiveUsage{bytes: archiveDiskFloor + (100 << 20), inodes: 1_000_000}, 4096, nil
		}
		return archiveUsage{bytes: archiveDiskFloor, inodes: 1_000_000}, 4096, nil
	}}
	if _, reserveErr := b.reserve(t.Context(), state, "bob", 1001, 512, -1); !errors.Is(reserveErr, errArchiveSpace) || probes != 2 {
		t.Fatalf("admission used the pre-export free space: probes=%d error=%v", probes, reserveErr)
	}
}

func TestFailedRemovalLeavesRestartableRetirement(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root bypasses permissions used to interrupt deletion")
	}
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	caller := principal.Principal{Account: "alice", UID: 1000}
	path, yes := "/caller/take", true
	d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil || d == nil {
		t.Fatalf("open test take: %v", err)
	}
	defer d.Close()
	blocked := filepath.Join(d.path, "output", "blocked")
	retired := filepath.Join(filepath.Dir(d.path), recordCleanupPrefix+filepath.Base(d.path))
	retiredBlocked := filepath.Join(retired, "output", "blocked")
	t.Cleanup(func() {
		_ = os.Chmod(blocked, 0o700)        //nolint:gosec // restore traversal on the test directory
		_ = os.Chmod(retiredBlocked, 0o700) //nolint:gosec // restore traversal on the test directory
	})
	must(t, os.Mkdir(blocked, 0o700))
	must(t, os.WriteFile(filepath.Join(blocked, "unremoved"), nil, 0o600))
	must(t, os.Chmod(blocked, 0))
	if discardErr := d.discard(t.Context()); discardErr == nil {
		t.Fatal("fixture did not interrupt deletion")
	}
	if _, statErr := os.Stat(d.path); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("partially deleted take remained under its active name: %v", statErr)
	}
	charges, err := recordingUsage(t.Context(), state, caller.UID, 4096)
	must(t, err)
	if charges.owner != takeReservation(4096) {
		t.Fatalf("interrupted take lost its reservation: %+v", charges)
	}
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	must(t, os.Chmod(retiredBlocked, 0o700)) //nolint:gosec // restore traversal on the test directory
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(retired); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("could not resume deletion: %v", statErr)
	}
}

func TestCancelledSweepDoesNotEnterEvenAnEmptyState(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := sweepRecordings(ctx, t.TempDir(), nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("cancelled sweep returned %v", err)
	}
}

// A take whose own session is over (its --minutes ran out, down) is still its owner's to stop and collect: another caller's sweep
// keeps it for a day, then retires it.
func TestATakeOfAnEndedSessionIsKeptForADay(t *testing.T) {
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	caller := principal.Principal{Account: "alice", UID: 1000}
	path, yes := "/caller/take", true
	d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	must(t, err)
	if d == nil {
		t.Fatal("no take")
	}
	private := d.path
	d.Close()
	metadata, err := json.Marshal(recordSession{ID: scope.SessionID, State: "ended", Boot: scope.BootID})
	must(t, err)
	seedSession(t, sessionsOf(state).(*sqlite.Store), "dev", metadata) //nolint:forcetypeassert // the fixture's store
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(private); statErr != nil {
		t.Fatalf("a fresh take of an ended session was retired: %v", statErr)
	}
	old := time.Now().Add(-25 * time.Hour)
	must(t, os.Chtimes(filepath.Join(private, "output"), old, old))
	must(t, sweepRecordings(t.Context(), state, sessionsOf(state)))
	if _, statErr := os.Stat(private); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("a day-old take of an ended session survived: %v", statErr)
	}
}
