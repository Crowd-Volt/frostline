package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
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

func (a archiveUsage) plus(b archiveUsage) archiveUsage {
	return archiveUsage{bytes: a.bytes + b.bytes, inodes: a.inodes + b.inodes}
}

type archiveBudget struct {
	active   map[uint32]archiveUsage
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

// reserve keeps disk usage, the floor and reservations in one admission check.
func (b *archiveBudget) reserve(ctx context.Context, state, account string, uid uint32, size int64) error {
	if size < 1 || size > maxArchiveBytes {
		return errArchiveInput
	}
	return b.reserveInput(ctx, state, account, uid, uint64(size), -1, 0, false)
}

func (b *archiveBudget) reservePush(ctx context.Context, state, account string, uid uint32, size int64, depth int, appSize int64, tree bool) error {
	if size < 0 || size > maxPushBytes || appSize < 0 || appSize > maxPushAppBytes || depth < 0 || depth > 37 {
		return errArchiveInput
	}
	return b.reserveInput(ctx, state, account, uid, uint64(size), depth, uint64(appSize), tree)
}

func (b *archiveBudget) reserveInput(ctx context.Context, state, account string, uid uint32, size uint64, pushDepth int, appSize uint64, tree bool) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if _, busy := b.active[uid]; busy {
		return errArchiveInput
	}
	_, block, err := b.volume(state)
	if err != nil {
		return err
	}
	// The tar needs one block per explicit member. Implicit parents can add
	// up to 31 more, and the extractor caps explicit and implicit paths together.
	nodes := min((size/512)*32, uint64(archiveInodeLimit)) + 16
	reserve := archiveUsage{bytes: 2*size + nodes*block, inodes: nodes}
	if pushDepth >= 0 {
		// Quarantine plus the saved and live copies, their parents, and
		// the saved store lock. Each file can consume one partial block.
		nodes = uint64(2*pushDepth + 8) //nolint:gosec // push depth is bounded above
		if appSize != 0 {
			nodes += 2 // the private plist directory and its only file
		}
		copies := uint64(3)
		if tree {
			// The quarantine tar, extracted tree, and live and saved trees.
			nodes += 3 * min((size/512)*32, uint64(archiveInodeLimit))
			copies = 4
		}
		reserve = archiveUsage{bytes: copies*size + appSize + nodes*block, inodes: nodes}
	}
	if err := b.checkSpace(ctx, state, account, uid, block, reserve); err != nil {
		return err
	}
	if b.active == nil {
		b.active = make(map[uint32]archiveUsage)
	}
	b.active[uid] = reserve
	b.held = b.held.plus(reserve)
	return nil
}

func (b *archiveBudget) volume(state string) (archiveUsage, uint64, error) {
	if b.probe != nil {
		return b.probe(state)
	}
	return archiveVolume(state)
}

// checkSpace is called under the admission mutex shared by uploads and takes.
func (b *archiveBudget) checkSpace(ctx context.Context, state, account string, uid uint32,
	block uint64, reserve archiveUsage) error {
	uidBytes, boxBytes := b.byteLimits()
	owner, total, err := installedUsage(ctx, filepath.Join(state, "apps"), account, block, boxBytes)
	if err != nil {
		return err
	}
	dataOwner, err := accountAppDataUsage(ctx, filepath.Join(state, "appdata"), account, block, uidBytes)
	if err != nil {
		return err
	}
	// Periodic saves do not reserve archive quota. Another account's
	// saved data contributes only to the sampled free-space floor.
	owner = owner.plus(dataOwner)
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
	if !archiveFits(free, owner.plus(takes.owner).plus(blobs.owner).plus(b.active[uid]), total.plus(takes.complete).plus(blobs.complete),
		b.held.plus(takes.active).plus(blobs.active), reserve, uidBytes, boxBytes) {
		return errArchiveSpace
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

func archiveFits(free, owner, installed, held, incoming archiveUsage, uidBytes, boxBytes uint64) bool {
	peak := held.plus(incoming)
	owner = owner.plus(incoming)
	box := installed.plus(peak)
	return peak.bytes+archiveDiskFloor <= free.bytes && peak.inodes+archiveInodeFloor <= free.inodes &&
		owner.bytes <= uidBytes && owner.inodes <= archiveUIDInodes &&
		box.bytes <= boxBytes && box.inodes <= archiveBoxInodes
}

func (b *archiveBudget) release(uid uint32) {
	b.mu.Lock()
	defer b.mu.Unlock()
	reserved := b.active[uid]
	b.held.bytes -= reserved.bytes
	b.held.inodes -= reserved.inodes
	delete(b.active, uid)
}

func installedUsage(ctx context.Context, root, account string, block, boxBytes uint64) (owner, total archiveUsage, err error) {
	return walkInstalledUsage(ctx, root, account, block, archiveUsage{bytes: boxBytes, inodes: archiveBoxInodes}, filepath.WalkDir)
}

func accountAppDataUsage(ctx context.Context, root, account string, block, uidBytes uint64) (archiveUsage, error) {
	walk := func(root string, visit fs.WalkDirFunc) error {
		fd, err := unix.Open(root, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		dir := os.NewFile(uintptr(fd), root) //nolint:gosec // a successful open returns a nonnegative descriptor
		defer func() { _ = dir.Close() }()
		for {
			if err := ctx.Err(); err != nil {
				return err
			}
			entries, err := dir.ReadDir(256)
			if err != nil && !errors.Is(err, io.EOF) {
				return err
			}
			for _, entry := range entries {
				name := entry.Name()
				if !ownsAppDataKey(account, name) {
					continue
				}
				if walkErr := filepath.WalkDir(filepath.Join(root, name), visit); walkErr != nil {
					return walkErr
				}
			}
			if errors.Is(err, io.EOF) {
				return nil
			}
		}
	}
	_, usage, err := walkInstalledUsage(ctx, root, "", block, archiveUsage{bytes: uidBytes, inodes: archiveUIDInodes}, walk)
	return usage, err
}

func ownsAppDataKey(account, name string) bool {
	if account == "" {
		// Solo-device data uses an unqualified device key.
		return !strings.HasPrefix(name, "@")
	}
	owner := "@" + account
	return name == owner || strings.HasPrefix(name, owner+"@")
}

func walkInstalledUsage(ctx context.Context, root, account string, block uint64, limit archiveUsage,
	walk func(string, fs.WalkDirFunc) error) (owner, total archiveUsage, err error) {
	err = walk(root, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			// Periodic saves replace their trees while admission walks them.
			if errors.Is(walkErr, fs.ErrNotExist) {
				return nil
			}
			return walkErr
		}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		info, statErr := entry.Info()
		if errors.Is(statErr, fs.ErrNotExist) {
			return nil
		}
		if statErr != nil {
			return statErr
		}
		usage := archiveUsage{bytes: block, inodes: 1}
		if info.Mode().IsRegular() {
			usage.bytes += uint64(info.Size()) //nolint:gosec // regular file size is nonnegative
		}
		total = total.plus(usage)
		relative, relErr := filepath.Rel(root, path)
		if relErr != nil {
			return relErr
		}
		first, _, _ := strings.Cut(relative, string(os.PathSeparator))
		// Root-level apps are shared. Conservatively charge them to each
		// account until installed-app ownership has a single durable ledger.
		if account == "" || first == account || strings.HasSuffix(first, ".app") || strings.HasPrefix(first, ".") {
			owner = owner.plus(usage)
		}
		if total.bytes > limit.bytes || total.inodes > limit.inodes {
			return errArchiveSpace
		}
		return nil
	})
	if err != nil {
		return owner, total, fmt.Errorf("account for %s: %w", filepath.Base(root), err)
	}
	return owner, total, nil
}
