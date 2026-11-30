package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/domain/room"
)

// AccountAppDataUsage is what account's saved app data (STATE/appdata, root) takes. It stops with over once it passes limit.
func AccountAppDataUsage(ctx context.Context, root, account string, block uint64, limit TreeUsage, over error) (TreeUsage, error) {
	walk := func(root string, visit fs.WalkDirFunc) error {
		fd, err := unix.Open(root, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("open the saved app data: %w", err)
		}
		dir := os.NewFile(uintptr(fd), root) //nolint:gosec // a successful open returns a nonnegative descriptor
		defer func() { _ = dir.Close() }()
		for {
			if err := ctx.Err(); err != nil {
				return fmt.Errorf("walk cancelled: %w", err)
			}
			entries, err := dir.ReadDir(256)
			if err != nil && !errors.Is(err, io.EOF) {
				return fmt.Errorf("list the saved app data: %w", err)
			}
			for _, entry := range entries {
				name := entry.Name()
				if !room.OwnsKey(account, name) {
					continue
				}
				if walkErr := filepath.WalkDir(filepath.Join(root, name), visit); walkErr != nil {
					return fmt.Errorf("walk saved app data: %w", walkErr)
				}
			}
			if errors.Is(err, io.EOF) {
				return nil
			}
		}
	}
	_, usage, err := WalkUsage(ctx, root, "", block, limit, over, walk)
	return usage, err
}

// savedStoresRead bounds the stores one refusal reads.
const savedStoresRead = 4096

var (
	savedBundleName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._-]{0,254}$`)
	savedDeviceName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,31}$`)
)

// savedDevice is the --device of a saved-data key of the account's ("" for its default device, false for a key that is not a
// device name).
func savedDevice(account, key string) (string, bool) {
	device := key
	if account != "" {
		device = strings.TrimPrefix(strings.TrimPrefix(key, "@"+account), "@")
	} else if key == "default" {
		device = ""
	}
	return device, device == "" || savedDeviceName.MatchString(device)
}

// SavedStores is account's saved-data stores under root with the size each one's meta.json records, for a refusal to name.
// It only reports: what it cannot read it leaves out. Only names a command line can carry are returned.
func SavedStores(root, account string) []room.SavedStore {
	keys, err := os.ReadDir(root)
	if err != nil {
		return nil
	}
	var stores []room.SavedStore
	for _, key := range keys {
		if !key.IsDir() || !room.OwnsKey(account, key.Name()) {
			continue
		}
		device, ok := savedDevice(account, key.Name())
		if !ok {
			continue
		}
		bundles, dirErr := os.ReadDir(filepath.Join(root, key.Name()))
		if dirErr != nil {
			continue
		}
		for _, bundle := range bundles {
			if !bundle.IsDir() || !savedBundleName.MatchString(bundle.Name()) {
				continue
			}
			if len(stores) == savedStoresRead {
				return stores
			}
			stores = append(stores, room.SavedStore{Device: device, Bundle: bundle.Name(), Bytes: savedBytes(filepath.Join(root, key.Name(), bundle.Name(), "meta.json"))})
		}
	}
	return stores
}

// savedBytes is the size a store's meta.json records (0 when it says none).
func savedBytes(path string) int64 {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a fixed name in the service's saved-data store
	if err != nil {
		return 0
	}
	defer func() { _ = file.Close() }()
	var meta struct {
		Bytes int64 `json:"bytes"`
	}
	if json.NewDecoder(io.LimitReader(file, 1<<16)).Decode(&meta) != nil {
		return 0
	}
	return max(meta.Bytes, 0)
}

// SweepStages removes the folders under root whose names start with prefix: the stages a core that died left behind. A root
// that is not there has none.
func SweepStages(root, prefix string) error {
	entries, err := os.ReadDir(root)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("list stale stages: %w", err)
	}
	for _, entry := range entries {
		if !strings.HasPrefix(entry.Name(), prefix) {
			continue
		}
		if err := os.RemoveAll(filepath.Join(root, entry.Name())); err != nil {
			return fmt.Errorf("remove a stale stage: %w", err)
		}
	}
	return nil
}
