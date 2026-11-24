package main

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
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
	active map[uint32]archiveUsage
	probe  func(string) (archiveUsage, uint64, error)
	held   archiveUsage
	mu     sync.Mutex
}

// reserve keeps disk usage, the floor and reservations in one admission check.
func (b *archiveBudget) reserve(ctx context.Context, state, account string, uid uint32, size int64) error {
	if size < 1 || size > maxArchiveBytes {
		return errArchiveInput
	}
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
	nodes := min(uint64(size/512)*32, uint64(archiveInodeLimit)) + 16 //nolint:gosec // size is checked against the positive archive range
	reserve := archiveUsage{bytes: 2*uint64(size) + nodes*block, inodes: nodes}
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
	owner, total, err := installedUsage(ctx, filepath.Join(state, "apps"), account, block)
	if err != nil {
		return err
	}
	if sweepErr := sweepRecordings(ctx, state); sweepErr != nil {
		return sweepErr
	}
	takes, err := recordingUsage(ctx, state, uid, block)
	if err != nil {
		return err
	}
	// Export may have allocated the tar and released the active reservation
	// before classification. Sample free space after that classification.
	free, _, err := b.volume(state)
	if err != nil {
		return err
	}
	if !archiveFits(free, owner.plus(takes.owner).plus(b.active[uid]), total.plus(takes.complete), b.held.plus(takes.active), reserve) {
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

func archiveFits(free, owner, installed, held, incoming archiveUsage) bool {
	peak := held.plus(incoming)
	owner = owner.plus(incoming)
	box := installed.plus(peak)
	return peak.bytes+archiveDiskFloor <= free.bytes && peak.inodes+archiveInodeFloor <= free.inodes &&
		owner.bytes <= archiveUIDBytes && owner.inodes <= archiveUIDInodes &&
		box.bytes <= archiveBoxBytes && box.inodes <= archiveBoxInodes
}

func (b *archiveBudget) release(uid uint32) {
	b.mu.Lock()
	defer b.mu.Unlock()
	reserved := b.active[uid]
	b.held.bytes -= reserved.bytes
	b.held.inodes -= reserved.inodes
	delete(b.active, uid)
}

func installedUsage(ctx context.Context, root, account string, block uint64) (owner, total archiveUsage, err error) {
	err = filepath.WalkDir(root, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			if path == root && errors.Is(walkErr, os.ErrNotExist) {
				return nil
			}
			return walkErr
		}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		info, statErr := entry.Info()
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
		if total.bytes > archiveBoxBytes || total.inodes > archiveBoxInodes {
			return errArchiveSpace
		}
		return nil
	})
	if err != nil {
		return owner, total, fmt.Errorf("account for installed apps: %w", err)
	}
	return owner, total, nil
}
