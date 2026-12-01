package hostfacts

import (
	"errors"
	"fmt"
	"syscall"
)

// ErrVolumeBlock is a volume that answers no block size.
var ErrVolumeBlock = errors.New("the volume reports no block size")

// Volume is what the volume holding path has free for an unprivileged caller (bytes and inodes), and the least a file takes on it:
// its block, and never under 4096.
func Volume(path string) (free TreeUsage, block uint64, err error) {
	var disk syscall.Statfs_t
	if err = syscall.Statfs(path, &disk); err != nil {
		return TreeUsage{}, 0, fmt.Errorf("inspect archive volume: %w", err)
	}
	if disk.Bsize <= 0 {
		return TreeUsage{}, 0, ErrVolumeBlock
	}
	block = uint64(disk.Bsize)
	if disk.Frsize > 0 {
		block = uint64(disk.Frsize)
	}
	return TreeUsage{Bytes: disk.Bavail * block, Inodes: disk.Ffree}, max(block, 4096), nil
}
