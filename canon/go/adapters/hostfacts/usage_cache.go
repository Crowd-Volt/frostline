package hostfacts

import (
	"context"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"io/fs"
	"path/filepath"
	"strings"
	"time"
)

// usageRescanEvery bounds the cache's age: the registry is walked whole at least this often.
const usageRescanEvery = 10 * time.Minute

// UsageCache is the last whole walk of the app registry (STATE/apps), per account, reused while the registry's fingerprint
// holds. The registry changes only by renames and unlinks (appstore.Install's rename or exchange, app removal), and each moves
// the modification time of its folder: the registry's own or a member's. The fingerprint is those folders and every entry in them, so
// it names every change; the walk at least every usageRescanEvery bounds anything else. MEASURED (lab 7, 4.38.39, 79 apps, 47k
// entries): every admission walked the whole registry, two per `test flow`, 189 ms of CPU each; the fingerprint is ~0.1 ms.
// The caller serializes its calls. A nil cache walks every time.
type UsageCache struct {
	now      func() time.Time // tests age the cache; nil is time.Now
	accounts map[string]cachedUsage
	walks    int // whole walks so far
}

type cachedUsage struct {
	scanned      time.Time
	key          [sha256.Size]byte
	block        uint64
	limit        TreeUsage
	owner, total TreeUsage
}

// Walk is WalkUsage, answered from the cache while root's fingerprint holds.
func (c *UsageCache) Walk(ctx context.Context, root, account string, block uint64, limit TreeUsage, over error,
	walk func(string, fs.WalkDirFunc) error) (owner, total TreeUsage, err error) {
	if c == nil {
		return WalkUsage(ctx, root, account, block, limit, over, walk)
	}
	now := time.Now
	if c.now != nil {
		now = c.now
	}
	at := now()
	key, keyErr := registryFingerprint(root, walk)
	if got, ok := c.accounts[account]; ok && keyErr == nil && got.key == key && got.block == block && got.limit == limit &&
		at.Sub(got.scanned) < usageRescanEvery && !at.Before(got.scanned) {
		return got.owner, got.total, nil
	}
	c.walks++
	owner, total, err = WalkUsage(ctx, root, account, block, limit, over, walk)
	if err != nil || keyErr != nil { // an over-limit or failed walk, or a registry that could not be listed, is never reused
		delete(c.accounts, account)
		return owner, total, err
	}
	if c.accounts == nil {
		c.accounts = map[string]cachedUsage{}
	}
	c.accounts[account] = cachedUsage{scanned: at, key: key, block: block, limit: limit, owner: owner, total: total}
	return owner, total, nil
}

// registryFingerprint hashes the registry folder and each member folder in it (any folder whose name is not an app's), with every
// entry of both levels: name, mode, size and modification time. It is taken before the walk, so a change during the walk makes the
// next admission walk again.
func registryFingerprint(root string, walk func(string, fs.WalkDirFunc) error) (key [sha256.Size]byte, err error) {
	h := sha256.New()
	err = walk(root, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		info, statErr := entry.Info()
		if statErr != nil {
			return fmt.Errorf("stat an entry: %w", statErr)
		}
		relative, relErr := filepath.Rel(root, path)
		if relErr != nil {
			return fmt.Errorf("place an entry: %w", relErr)
		}
		h.Write([]byte(relative))
		h.Write([]byte{0})
		var word [8]byte
		for _, v := range []uint64{uint64(info.Mode()), uint64(info.Size()), uint64(info.ModTime().UnixNano())} { //nolint:gosec // bits, not quantities
			binary.LittleEndian.PutUint64(word[:], v)
			h.Write(word[:])
		}
		if entry.IsDir() && (strings.HasSuffix(relative, ".app") || strings.ContainsRune(relative, filepath.Separator)) {
			return fs.SkipDir // an app, or any folder in a member's: its own line names its changes
		}
		return nil
	})
	copy(key[:], h.Sum(nil))
	return key, err
}
