package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/adapters/workspace"
	"frostline/ports"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/room"
	"frostline/schema"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

var errRecordDirectory = errors.New("deferred recording directory is unavailable")

type takeIdentity struct {
	Instance string        `json:"instance"`
	Account  string        `json:"account"`
	Device   wire.DeviceID `json:"device"`
	recordScope
	UID uint32 `json:"uid"`
}

type recordDirectory struct {
	take   *os.Root
	lock   *os.File
	blobs  *blobStore // the member stores a remote stop moves its archive into; nil parks nothing
	path   string
	action recordAction
}

// openRecordDirectory never opens a caller-supplied path on the service host.
// Its identity is persisted separately from any file written by the recorder.
func openRecordDirectory(state string, principal principal.Principal, device wire.DeviceID, scope recordScope,
	args *schema.RecordArgs) (*recordDirectory, error) {
	if principal.Account == "" || device == "" || scope.SessionID == "" || scope.BootID == "" {
		return nil, errRecordDirectory
	}
	key, action, err := recordKey(principal.UID, args)
	if err != nil {
		return nil, err
	}
	base, err := (&workspace.Space{State: state}).Root()
	if err != nil {
		return nil, err
	}
	root, err := os.OpenRoot(base)
	if err != nil {
		return nil, fmt.Errorf("open deferred recording root: %w", err)
	}
	defer func() { _ = root.Close() }()
	identity := &takeIdentity{recordScope: scope, Account: principal.Account, Device: device, UID: principal.UID}
	if action == recordBackground {
		identity.Instance = rand.Text()
		return createTake(root, base, key, identity, takeSize(args))
	}
	take, err := openTake(root, key)
	if err != nil {
		return nil, err
	}
	d := &recordDirectory{take: take, path: filepath.Join(base, key), action: action}
	if err := d.bind(identity); err != nil {
		d.Close()
		return nil, err
	}
	return d, nil
}

func createTake(root *os.Root, base, key string, identity *takeIdentity, size room.Take) (*recordDirectory, error) {
	staged, err := workspace.Stage(base, ports.ScratchTake)
	if err != nil {
		return nil, fmt.Errorf("stage recording: %w", err)
	}
	name := filepath.Base(staged)
	defer func() { _ = root.RemoveAll(name) }()
	take, err := openTake(root, name)
	if err != nil {
		return nil, err
	}
	d := &recordDirectory{take: take, path: staged, action: recordBackground}
	if bindErr := d.bind(identity); bindErr != nil {
		d.Close()
		return nil, bindErr
	}
	if publishErr := workspace.PublishTake(base, name, key, d.take, size.MB, size.Frames, errRecordDirectory); publishErr != nil {
		d.Close()
		return nil, publishErr
	}
	d.path = filepath.Join(base, key)
	return d, nil
}

// takeSize is how big the call's take is held at: what its --max-mb, or its --seconds at its frame rate, can write.
func takeSize(args *schema.RecordArgs) room.Take {
	return room.SizeTake(lifecycleverbs.TakeAsk(args), lifecycleverbs.TakeCapMB, lifecycleverbs.TakeCapFrames)
}

func holding(t room.Take, block uint64) archiveUsage {
	u := t.Reserve(block)
	return archiveUsage{bytes: u.Bytes, inodes: u.Inodes}
}

// beginRecording reserves a take, sized by its call, before creating a
// directory. Every archive upload shares the same admission mutex.
func (b *archiveBudget) beginRecording(ctx context.Context, state string, principal principal.Principal,
	device wire.DeviceID, scope recordScope, args *schema.RecordArgs) (*recordDirectory, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	_, block, err := b.volume(state)
	if err != nil {
		return nil, err
	}
	if err := b.checkSpace(ctx, state, principal.Account, principal.UID, block, holding(takeSize(args), block), false); err != nil {
		return nil, err
	}
	return openRecordDirectory(state, principal, device, scope, args)
}

// reserveTar holds d's tar, sized from its output folder, as an upload is held (release ends it); a made tar needs none (handle 0).
func (b *archiveBudget) reserveTar(ctx context.Context, state string, p principal.Principal, d *recordDirectory) (uint64, error) {
	if _, err := d.take.Lstat(recordTarName); err == nil {
		return 0, nil
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	_, block, err := b.volume(state)
	if err != nil {
		return 0, err
	}
	_, out, err := installedUsage(ctx, nil, filepath.Join(d.path, "output"), "", block, archiveBoxBytes)
	if err != nil {
		return 0, err
	}
	t := room.TarReserve(out.bytes, out.inodes, block)
	need := archiveUsage{bytes: t.Bytes, inodes: t.Inodes}
	if err = b.checkSpace(ctx, state, p.Account, p.UID, block, need, false); err != nil {
		if errors.Is(err, errArchiveSpace) {
			err = fmt.Errorf("%w: %w", lifecycleverbs.ErrTakeSpace, err)
		}
		return 0, err
	}
	b.held = b.held.plus(need)
	return b.book.Add(p.UID, need), nil
}

func takeReservation(block uint64) archiveUsage {
	inodes := uint64(maxRecordEntries) + 16
	return archiveUsage{bytes: 2*maxRecordArtifact + inodes*block, inodes: inodes}
}

type recordingCharges struct {
	owner    archiveUsage
	complete archiveUsage
	active   archiveUsage
}

func recordingUsage(ctx context.Context, state string, uid uint32, block uint64) (recordingCharges, error) {
	var charges recordingCharges
	root := filepath.Join(state, "core-io")
	info, err := os.Lstat(root)
	if errors.Is(err, os.ErrNotExist) {
		return charges, nil
	}
	if err != nil || !privateTakeMode(info, os.ModeDir|0o700) {
		return charges, errRecordDirectory
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		return charges, fmt.Errorf("list committed recording reservations: %w", err)
	}
	prefix := "take-" + strconv.FormatUint(uint64(uid), 10) + "-"
	for _, entry := range entries {
		if err := ctx.Err(); err != nil {
			return charges, fmt.Errorf("account for recordings: %w", err)
		}
		key := strings.TrimPrefix(entry.Name(), recordCleanupPrefix)
		retired := key != entry.Name()
		if !strings.HasPrefix(key, "take-") {
			continue
		}
		if !entry.IsDir() {
			return charges, errRecordDirectory
		}
		take := filepath.Join(root, entry.Name())
		usage := takeReservation(block)
		if retired {
			// A partially removed tree may no longer be enumerable.
			// Retain its full reservation until deletion completes.
			charges.complete = charges.complete.plus(usage)
		} else {
			finished, finishErr := finishedRecording(take)
			if finishErr != nil {
				return charges, finishErr
			}
			if finished {
				_, actual, usageErr := installedUsage(ctx, nil, take, "", block, archiveBoxBytes)
				if usageErr != nil {
					return charges, usageErr
				}
				usage = actual
				charges.complete = charges.complete.plus(usage)
			} else {
				if mb, frames, ok := workspace.ReadTakeSizing(take, lifecycleverbs.TakeCapMB, lifecycleverbs.TakeCapFrames); ok {
					usage = holding(room.Take{MB: mb, Frames: frames}, block)
				}
				charges.active = charges.active.plus(usage)
			}
		}
		if strings.HasPrefix(key, prefix) {
			charges.owner = charges.owner.plus(usage)
		}
	}
	return charges, nil
}

func finishedRecording(path string) (bool, error) {
	st, err := os.Lstat(filepath.Join(path, "exported"))
	if errors.Is(err, os.ErrNotExist) {
		return false, nil
	}
	if err != nil || !privateTakeMode(st, 0o600) || st.Size() != 0 {
		return false, errRecordDirectory
	}
	return true, nil
}

func (d *recordDirectory) markExported() error {
	marker, err := d.take.OpenFile("exported", os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if errors.Is(err, os.ErrExist) {
		_, markerErr := finishedRecording(d.path)
		return markerErr
	}
	if err != nil {
		return fmt.Errorf("record artifact export: %w", err)
	}
	if err := marker.Close(); err != nil {
		return fmt.Errorf("close artifact export marker: %w", err)
	}
	return nil
}

func openTake(root *os.Root, key string) (*os.Root, error) {
	st, err := root.Lstat(key)
	if err != nil || !privateTakeMode(st, os.ModeDir|0o700) {
		return nil, errRecordDirectory
	}
	take, err := root.OpenRoot(key)
	if err != nil {
		return nil, errRecordDirectory
	}
	current, err := take.Stat(".")
	if err != nil || !os.SameFile(st, current) {
		_ = take.Close()
		return nil, errRecordDirectory
	}
	return take, nil
}

func openRecordIdentity(take *os.Root) (*os.File, error) {
	dir, err := take.Open(".")
	if err != nil {
		return nil, fmt.Errorf("pin recording identity directory: %w", err)
	}
	defer func() { _ = dir.Close() }()
	// Use openat directly so O_NOFOLLOW applies to the identity leaf.
	fd, err := unix.Openat(int(dir.Fd()), "identity.json",
		unix.O_RDONLY|unix.O_NONBLOCK|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("open recording identity leaf: %w", err)
	}
	file := os.NewFile(uintptr(fd), "recording-identity") //nolint:gosec // descriptor from successful openat
	if file == nil {
		_ = unix.Close(fd)
		return nil, errRecordDirectory
	}
	return file, nil
}

func (d *recordDirectory) bind(want *takeIdentity) error {
	if _, err := d.take.Lstat("cancelled"); !errors.Is(err, os.ErrNotExist) {
		return errRecordDirectory
	}

	var lock *os.File
	var err error
	if d.action == recordBackground {
		lock, err = d.take.OpenFile("identity.json", os.O_RDWR|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	} else {
		lock, err = openRecordIdentity(d.take)
	}
	if err != nil {
		return errRecordDirectory
	}
	d.lock = lock
	st, err := lock.Stat()
	if err != nil || !privateTakeMode(st, 0o600) || st.Size() > 4096 {
		return errRecordDirectory
	}
	if lockErr := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); lockErr != nil {
		return errRecordDirectory
	}
	data, err := json.Marshal(want)
	if err != nil {
		return errRecordDirectory
	}
	if d.action == recordBackground {
		if _, writeErr := lock.Write(data); writeErr != nil {
			return errRecordDirectory
		}
		if syncErr := lock.Sync(); syncErr != nil {
			return fmt.Errorf("sync recording identity: %w", syncErr)
		}
		if workerErr := d.take.WriteFile("worker.lock", nil, 0o600); workerErr != nil {
			return fmt.Errorf("initialize recording worker lock: %w", workerErr)
		}
		// The operational tree stays separate from the identity and lock file.
		if mkdirErr := d.take.Mkdir("output", 0o700); mkdirErr != nil {
			return errRecordDirectory
		}
		return nil
	}
	existing, err := io.ReadAll(io.LimitReader(lock, 4097))
	var saved takeIdentity
	if err != nil || json.Unmarshal(existing, &saved) != nil || saved.Instance == "" {
		return errRecordDirectory
	}
	want.Instance = saved.Instance
	data, err = json.Marshal(want)
	if err != nil || !bytes.Equal(existing, data) {
		return errRecordDirectory
	}
	output, err := d.take.Lstat("output")
	if err != nil || !privateTakeMode(output, os.ModeDir|0o700) {
		return errRecordDirectory
	}
	return d.cleanupArtifacts()
}

func (d *recordDirectory) cleanupArtifacts() error {
	entries, err := os.ReadDir(d.path)
	if err != nil {
		return fmt.Errorf("list interrupted recording artifacts: %w", err)
	}
	for _, entry := range entries {
		if name := entry.Name(); strings.HasPrefix(name, ".artifact-") && strings.HasSuffix(name, ".tar") {
			if err := d.take.Remove(name); err != nil {
				return fmt.Errorf("remove interrupted recording artifact: %w", err)
			}
		}
	}
	return nil
}

func privateTakeMode(st os.FileInfo, mode os.FileMode) bool {
	if st == nil || st.Mode() != mode {
		return false
	}
	info, ok := st.Sys().(*syscall.Stat_t)
	return ok && int(info.Uid) == os.Geteuid() && (mode.IsDir() || info.Nlink == 1)
}

func (d *recordDirectory) Close() {
	if d.lock != nil {
		_ = d.lock.Close()
	}
	_ = d.take.Close()
}
