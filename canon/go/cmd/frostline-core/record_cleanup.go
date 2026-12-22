package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/adapters/workspace"
	"frostline/domain/room"
	"frostline/internal/lockwait"
	"frostline/internal/strictjson"
)

const recordCleanupPrefix = workspace.TakeRetired

func (d *recordDirectory) discard(ctx context.Context) error {
	worker, err := d.take.OpenFile("worker.lock", os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fmt.Errorf("open worker lock: %w", err)
	}
	defer func() { _ = worker.Close() }()
	info, err := worker.Stat()
	if err != nil || !privateTakeMode(info, 0o600) {
		return errRecordDirectory
	}
	if lockErr := syscall.Flock(int(worker.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); lockErr != nil {
		if errors.Is(lockErr, syscall.EWOULDBLOCK) {
			return nil
		}
		return fmt.Errorf("lock deferred worker: %w", lockErr)
	}
	if ctxErr := ctx.Err(); ctxErr != nil {
		return ctxErr
	}
	// Publish the deletion intent while the name and both locks still
	// identify this instance. A delayed worker cannot bind a replacement.
	if markerErr := d.take.WriteFile("cancelled", nil, 0o600); markerErr != nil {
		return fmt.Errorf("cancel deferred recording: %w", markerErr)
	}
	dir, key := filepath.Dir(d.path), filepath.Base(d.path)
	cleanup := filepath.Join(dir, recordCleanupPrefix+key)
	if renameErr := unix.Renameat2(unix.AT_FDCWD, d.path, unix.AT_FDCWD, cleanup, unix.RENAME_NOREPLACE); renameErr != nil {
		return fmt.Errorf("retire recording: %w", renameErr)
	}
	parent, err := os.Open(dir) //nolint:gosec // private recording root
	if err != nil {
		return fmt.Errorf("pin recording cleanup directory: %w", err)
	}
	defer func() { _ = parent.Close() }()
	if syncErr := parent.Sync(); syncErr != nil {
		return fmt.Errorf("sync recording cleanup intent: %w", syncErr)
	}
	return removeRetiredTake(cleanup)
}

func removeRetiredTake(path string) error {
	if err := os.RemoveAll(path); err != nil {
		return fmt.Errorf("remove deferred recording: %w", err)
	}
	return nil
}

// sweepRecordings resumes interrupted deletion and retires takes that have lost
// their source session, and those no recorder ever began. A worker with a held lock keeps the take intact.
func sweepRecordings(ctx context.Context, state string, sessions hostfacts.SessionBook) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	base := filepath.Join(state, "core-io")
	info, err := os.Lstat(base)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil || !privateTakeMode(info, os.ModeDir|0o700) {
		return errRecordDirectory
	}
	entries, err := os.ReadDir(base)
	if err != nil {
		return fmt.Errorf("list recording cleanup candidates: %w", err)
	}
	root, err := os.OpenRoot(base)
	if err != nil {
		return fmt.Errorf("pin recording cleanup root: %w", err)
	}
	defer func() { _ = root.Close() }()
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), recordCleanupPrefix+"take-") {
			if ctxErr := ctx.Err(); ctxErr != nil {
				return ctxErr
			}
			_ = removeRetiredTake(filepath.Join(base, entry.Name())) // still counted if removal is incomplete
			continue
		}
		if !strings.HasPrefix(entry.Name(), "take-") {
			continue
		}
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("sweep recordings: %w", err)
		}
		if err := sweepTake(ctx, state, sessions, root, entry.Name()); err != nil {
			return err
		}
	}
	return nil
}

// idleTake is a take no call has open, locked against one; nil when a call has it.
func idleTake(state string, root *os.Root, key string) (*recordDirectory, error) {
	take, err := openTake(root, key)
	if err != nil {
		return nil, err
	}
	d := &recordDirectory{take: take, path: filepath.Join(state, "core-io", key)}
	if d.lock, err = openRecordIdentity(take); err != nil {
		d.Close()
		return nil, fmt.Errorf("open recording identity for sweep: %w", err)
	}
	if lockErr := syscall.Flock(int(d.lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); lockErr != nil {
		d.Close()
		if errors.Is(lockErr, syscall.EWOULDBLOCK) {
			return nil, nil //nolint:nilnil // a take a call has open is no error and no idle take
		}
		return nil, fmt.Errorf("lock recording for sweep: %w", lockErr)
	}
	return d, nil
}

// yieldTakes removes the recordings use.Yield lets go for a call that would be refused: copies of what the caller has, that no call
// has open. It is called under the admission mutex.
func yieldTakes(ctx context.Context, state string, use *room.Use, limits *room.Limits) error {
	root, err := os.OpenRoot(filepath.Join(state, "core-io"))
	if err != nil {
		return fmt.Errorf("pin the recordings: %w", err)
	}
	defer func() { _ = root.Close() }()
	idle := map[string]*recordDirectory{}
	defer func() {
		for _, d := range idle {
			d.Close()
		}
	}()
	for i := range use.Recordings {
		t := &use.Recordings[i]
		if t.Collected.IsZero() {
			continue
		}
		if d, openErr := idleTake(state, root, t.Key); openErr == nil && d != nil {
			idle[t.Key] = d
		} else {
			t.Collected = time.Time{}
		}
	}
	for _, t := range use.Yield(limits) {
		if d := idle[t.Key]; d != nil {
			if err := d.discard(ctx); err != nil {
				return err
			}
		}
	}
	return nil
}

func sweepTake(ctx context.Context, state string, sessions hostfacts.SessionBook, root *os.Root, key string) error {
	d, err := idleTake(state, root, key)
	if err != nil || d == nil {
		return err
	}
	defer d.Close()
	take, identity := d.take, d.lock
	info, err := identity.Stat()
	if err != nil || !privateTakeMode(info, 0o600) || info.Size() > 4096 {
		return errRecordDirectory
	}
	data, err := io.ReadAll(io.LimitReader(identity, 4097))
	var saved takeIdentity
	if err != nil || len(data) > 4096 || strictjson.Validate(data) != nil || json.Unmarshal(data, &saved) != nil || saved.SessionID == "" || saved.BootID == "" {
		return nil // identity is unknown
	}
	currentBoot, err := recordBootID()
	if err != nil {
		return err
	}
	session, sessionErr := recordDeviceSession(ctx, sessions, saved.Device)
	if ctxErr := ctx.Err(); ctxErr != nil {
		return ctxErr
	}
	if sessionErr != nil && !errors.Is(sessionErr, os.ErrNotExist) {
		return nil // unreadable or invalid session metadata is not proof of death
	}
	if sessionErr != nil || currentBoot != saved.BootID || session.Boot != currentBoot || session.ID != saved.SessionID ||
		(session.State == "ended" || session.State == "failed") && !hostfacts.EndedTakeKept(take) {
		return d.discard(ctx)
	}
	if _, cancelErr := take.Lstat("cancelled"); cancelErr == nil || workspace.TakeNeverBegan(d.path) {
		return d.discard(ctx)
	} else if !errors.Is(cancelErr, os.ErrNotExist) {
		return fmt.Errorf("inspect cancellation marker: %w", cancelErr)
	}
	if cleanupErr := d.cleanupArtifacts(); cleanupErr != nil {
		return cleanupErr
	}

	return nil
}

func (d *recordDirectory) awaitWorkerIdle(ctx context.Context, within time.Duration) error {
	w, err := d.take.OpenFile("worker.lock", os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fmt.Errorf("worker lock: %w", err)
	}
	defer func() { _ = w.Close() }()
	if info, e := w.Stat(); e != nil || !privateTakeMode(info, 0o600) {
		return errRecordDirectory
	}
	if err = lockwait.Within(ctx, w, syscall.LOCK_EX, within); errors.Is(err, lockwait.ErrTimeout) {
		return errRecordArtifact
	} else if err != nil {
		return fmt.Errorf("wait for worker: %w", err)
	}
	return nil
}
