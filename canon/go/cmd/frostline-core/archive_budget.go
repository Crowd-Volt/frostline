package main

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/domain/room"
	"frostline/internal/holdbook"
)

const (
	archiveDiskFloor  = 10 << 30
	archiveInodeFloor = 50000
	archiveUIDBytes   = 20 << 30
	archiveBoxBytes   = 4 * archiveUIDBytes
	archiveUIDInodes  = 200000
	archiveBoxInodes  = 4 * archiveUIDInodes
	archiveInodeLimit = 50000
)

var errArchiveSpace = errors.New("archive would exceed caller or box storage limits")

type archiveUsage struct {
	bytes  uint64
	inodes uint64
}

func (a archiveUsage) room() room.Usage { return room.Usage{Bytes: a.bytes, Inodes: a.inodes} }

func (a archiveUsage) plus(b archiveUsage) archiveUsage {
	return archiveUsage{bytes: a.bytes + b.bytes, inodes: a.inodes + b.inodes}
}

func (a archiveUsage) minus(b archiveUsage) archiveUsage {
	return archiveUsage{bytes: a.bytes - b.bytes, inodes: a.inodes - b.inodes}
}

type archiveBudget struct {
	book     holdbook.Book[archiveUsage] // the live holds, one per caller, each ended or changed by its own handle only
	probe    func(string) (archiveUsage, uint64, error)
	clock    func() time.Time      // tests age partial blobs
	sessions hostfacts.SessionBook // the session store the recording sweep asks whether a take's session is live
	blobs    blobLedgerCache       // member blob stores' last scans
	held     archiveUsage
	uidLimit uint64 // tests lower it so their sparse files stay small; zero is archiveUIDBytes
	mu       sync.Mutex
}

// byteLimits is what one caller and the box may hold. The box holds archiveBoxBytes/archiveUIDBytes callers' worth.
func (b *archiveBudget) byteLimits() (uid, box uint64) {
	uid = b.uidLimit
	if uid == 0 {
		uid = archiveUIDBytes
	}
	return uid, uid * (archiveBoxBytes / archiveUIDBytes)
}

func (b *archiveBudget) blobLedger() *blobLedgerCache { return &b.blobs }

// reserve keeps disk usage, the floor and reservations in one admission check. It answers the hold's handle: only that handle
// ends or resizes the hold (release, resize), whatever else the caller starts meanwhile.
func (b *archiveBudget) reserve(ctx context.Context, state, account string, uid uint32, size int64) (uint64, error) {
	if size < 1 || size > maxArchiveBytes {
		return 0, errArchiveInput
	}
	return b.reserveInput(ctx, state, account, uid, uint64(size), -1, false)
}

func (b *archiveBudget) reservePush(ctx context.Context, state, account string, uid uint32, size int64, depth int, tree bool) (uint64, error) {
	if size < 0 || size > maxPushBytes || depth < 0 || depth > 37 {
		return 0, errArchiveInput
	}
	return b.reserveInput(ctx, state, account, uid, uint64(size), depth, tree)
}

// archiveReserve is the room an input of size bytes needs: twice its size, and the tar needs one block per explicit member.
// Implicit parents can add up to 31 more, and the extractor caps explicit and implicit paths together.
func archiveReserve(size, block uint64) archiveUsage {
	nodes := min((size/512)*32, uint64(archiveInodeLimit)) + 16
	return archiveUsage{bytes: 2*size + nodes*block, inodes: nodes}
}

func (b *archiveBudget) reserveInput(ctx context.Context, state, account string, uid uint32, size uint64, pushDepth int, tree bool) (uint64, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.book.Busy(uid) {
		return 0, errArchiveInput
	}
	_, block, err := b.volume(state)
	if err != nil {
		return 0, err
	}
	reserve := archiveReserve(size, block)
	if pushDepth >= 0 {
		// Quarantine plus the saved and live copies, their parents, and
		// the saved store lock. Each file can consume one partial block.
		nodes := uint64(2*pushDepth + 8) //nolint:gosec // push depth is bounded above
		copies := uint64(3)
		if tree {
			// The quarantine tar, extracted tree, and live and saved trees.
			nodes += 3 * min((size/512)*32, uint64(archiveInodeLimit))
			copies = 4
		}
		reserve = archiveUsage{bytes: copies*size + nodes*block, inodes: nodes}
	}
	// Only a push writes into an app's saved data, so only a push is held against what the account has saved.
	if err := b.checkSpace(ctx, state, account, uid, block, reserve, pushDepth >= 0); err != nil {
		return 0, err
	}
	b.held = b.held.plus(reserve)
	return b.book.Add(uid, reserve), nil
}

// resize makes a live archive hold the room an input of size bytes needs, in one step under the lock: the hold's own room is
// left out while the wider one is judged, and a refusal leaves the hold exactly as it was. A handle that is not live is refused.
func (b *archiveBudget) resize(ctx context.Context, state, account string, handle uint64, size int64) error {
	return b.fit(ctx, state, account, handle, size, -1)
}

// fit is resize for archives that have been read, making entries files, folders and links (-1: not counted, guessed). The
// guess stops at one archive's cap, so several trees are held by their own count.
func (b *archiveBudget) fit(ctx context.Context, state, account string, handle uint64, size int64, entries int) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	old, live := b.book.Get(handle)
	if !live || size < 1 || size > maxArchiveBytes {
		return errArchiveInput
	}
	_, block, err := b.volume(state)
	if err != nil {
		return err
	}
	next := archiveReserve(uint64(size), block)
	if entries >= 0 {
		t := room.TreeReserve(uint64(size), uint64(entries), block)
		next = archiveUsage{bytes: t.Bytes, inodes: t.Inodes}
	}
	b.held = b.held.minus(old)
	b.book.Put(handle, archiveUsage{})
	if err = b.checkSpace(ctx, state, account, holdbook.UID(handle), block, next, false); err != nil {
		next = old
	}
	b.held = b.held.plus(next)
	b.book.Put(handle, next)
	return err
}

func (b *archiveBudget) volume(state string) (archiveUsage, uint64, error) {
	if b.probe != nil {
		return b.probe(state)
	}
	return archiveVolume(state)
}

// checkSpace is called under the admission mutex shared by uploads and takes. savedData adds the account's saved app data,
// for the call that writes into it (push-file): apps save without asking this budget, so counting it against every call only
// locked a long-used account out of `add` and `test` while bounding nothing. The free-space floor below counts it always.
func (b *archiveBudget) checkSpace(ctx context.Context, state, account string, uid uint32,
	block uint64, reserve archiveUsage, savedData bool) error {
	uidBytes, boxBytes := b.byteLimits()
	limits := &room.Limits{Floor: room.Usage{Bytes: archiveDiskFloor, Inodes: archiveInodeFloor},
		UID: room.Usage{Bytes: uidBytes, Inodes: archiveUIDInodes}, Box: room.Usage{Bytes: boxBytes, Inodes: archiveBoxInodes}}
	saved := func() []room.SavedStore { return hostfacts.SavedStores(filepath.Join(state, "appdata"), account) }
	apps, total, err := installedUsage(ctx, filepath.Join(state, "apps"), account, block, boxBytes)
	if errors.Is(err, errArchiveSpace) {
		return room.AppsOver(limits, err)
	}
	if err != nil {
		return err
	}
	var data hostfacts.TreeUsage
	if savedData {
		data, err = hostfacts.AccountAppDataUsage(ctx, filepath.Join(state, "appdata"), account, block,
			hostfacts.TreeUsage{Bytes: uidBytes, Inodes: archiveUIDInodes}, errArchiveSpace)
		if errors.Is(err, errArchiveSpace) {
			return room.SavedOver(limits, saved(), err)
		}
		if err != nil {
			return err
		}
	}
	if sweepErr := sweepRecordings(ctx, state, b.sessions); sweepErr != nil {
		return sweepErr
	}
	takes, err := recordingUsage(ctx, state, uid, block)
	if err != nil {
		return err
	}
	// Member blob stores (remote uploads) are part of the same ledger (ruling 23): committed blobs and partial uploads of
	// every member count against the floor and the box, and the caller's own against its share.
	now := time.Now
	if b.clock != nil {
		now = b.clock
	}
	blobs, err := b.blobs.usage(ctx, state, uid, block, now())
	if err != nil {
		return err
	}
	// Export may have allocated the tar and released the active reservation
	// before classification. Sample free space after that classification.
	free, _, err := b.volume(state)
	if err != nil {
		return err
	}
	use := &room.Use{Free: free.room(), Installed: total.plus(takes.complete).plus(blobs.complete).room(),
		Peak: b.held.plus(takes.active).plus(blobs.active).room(), Apps: apps.room(), Saved: room.Usage(data),
		Takes: takes.owner.room(), Uploads: blobs.owner.room(), Held: b.book.Of(uid).room(), Incoming: reserve.room()}
	if refused := room.Judge(use, limits, saved, errArchiveSpace); refused != nil {
		return refused
	}
	return nil
}

func archiveVolume(state string) (archiveUsage, uint64, error) {
	var disk syscall.Statfs_t
	if err := syscall.Statfs(state, &disk); err != nil {
		return archiveUsage{}, 0, fmt.Errorf("inspect archive volume: %w", err)
	}
	if disk.Bsize <= 0 {
		return archiveUsage{}, 0, errArchiveSpace
	}
	block := uint64(disk.Bsize)
	if disk.Frsize > 0 {
		block = uint64(disk.Frsize)
	}
	return archiveUsage{bytes: disk.Bavail * block, inodes: disk.Ffree}, max(block, 4096), nil
}

// release ends the hold the handle names, and no other.
func (b *archiveBudget) release(handle uint64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if reserved, live := b.book.Drop(handle); live {
		b.held = b.held.minus(reserved)
	}
}

func usageOf(u hostfacts.TreeUsage) archiveUsage {
	return archiveUsage{bytes: u.Bytes, inodes: u.Inodes}
}

func installedUsage(ctx context.Context, root, account string, block, boxBytes uint64) (owner, total archiveUsage, err error) {
	o, t, err := hostfacts.WalkUsage(ctx, root, account, block, hostfacts.TreeUsage{Bytes: boxBytes, Inodes: archiveBoxInodes}, errArchiveSpace, filepath.WalkDir)
	return usageOf(o), usageOf(t), err
}
