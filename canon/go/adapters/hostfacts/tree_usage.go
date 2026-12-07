package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// TreeUsage is what a tree takes on disk: bytes (whole blocks) and inodes.
type TreeUsage struct{ Bytes, Inodes uint64 }

func (a TreeUsage) plus(b TreeUsage) TreeUsage {
	return TreeUsage{Bytes: a.Bytes + b.Bytes, Inodes: a.Inodes + b.Inodes}
}

// WalkUsage adds up what every entry the walk visits takes (a block and an inode, and a regular file's bytes) and what part of
// it is account's: root-level apps are shared, so they count for every account until installed-app ownership has a single
// durable ledger. An empty account owns everything. A file with more than one name (the app store shares a file that copies of
// one build hold byte for byte) counts once, at the first name the walk visits. It stops with over once the total passes limit.
func WalkUsage(ctx context.Context, root, account string, block uint64, limit TreeUsage, over error,
	walk func(string, fs.WalkDirFunc) error) (owner, total TreeUsage, err error) {
	seen := map[[2]uint64]bool{}
	err = walk(root, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			// Periodic saves replace their trees while admission walks them.
			if errors.Is(walkErr, fs.ErrNotExist) {
				return nil
			}
			return walkErr
		}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return fmt.Errorf("walk cancelled: %w", ctxErr)
		}
		info, statErr := entry.Info()
		if errors.Is(statErr, fs.ErrNotExist) {
			return nil
		}
		if statErr != nil {
			return fmt.Errorf("stat an entry: %w", statErr)
		}
		if id, linked := fileID(info); linked && info.Mode().IsRegular() {
			if seen[id] {
				return nil
			}
			seen[id] = true
		}
		usage := TreeUsage{Bytes: block, Inodes: 1}
		if info.Mode().IsRegular() {
			usage.Bytes += uint64(info.Size()) //nolint:gosec // regular file size is nonnegative
		}
		total = total.plus(usage)
		relative, relErr := filepath.Rel(root, path)
		if relErr != nil {
			return fmt.Errorf("place an entry: %w", relErr)
		}
		first, _, _ := strings.Cut(relative, string(os.PathSeparator))
		if account == "" || first == account || strings.HasSuffix(first, ".app") || strings.HasPrefix(first, ".") {
			owner = owner.plus(usage)
		}
		if total.Bytes > limit.Bytes || total.Inodes > limit.Inodes {
			return over
		}
		return nil
	})
	if err != nil {
		return owner, total, fmt.Errorf("account for %s: %w", filepath.Base(root), err)
	}
	return owner, total, nil
}
