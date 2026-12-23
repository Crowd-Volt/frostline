//go:build linux

package appstore

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/sampler"
)

// HoldCopy keeps the copy a launch made of its app (dir, a folder of STATE/frostline-apps whose receipt has the sha256 receipt) until
// release, for one more launch of that very build: the cleanup after each launch (frostline_core.prune_staged) keeps the two newest of
// an app and what a live session runs, and skips a folder that is locked. ok is false when the copy is not there, or is another.
func (s Store) HoldCopy(ctx context.Context, dir, receipt string) (release func(), ok bool) {
	for range 3 { // it can be taken away and made again by other launches between two looks
		if release, ok = s.holdOnce(ctx, dir, receipt); ok {
			break
		}
	}
	return release, ok
}

func (s Store) holdOnce(ctx context.Context, dir, receipt string) (release func(), ok bool) {
	if filepath.Dir(dir) != filepath.Join(s.State, "frostline-apps") {
		return nil, false
	}
	fd, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, false
	}
	there := func() bool { return isAt(fd, dir) && holdsReceipt(dir, receipt) }
	bound, stop := context.WithTimeout(ctx, holdWait)
	defer stop()
	err = sampler.Until(bound, sampler.Retry, holdEvery, func(context.Context) (bool, error) {
		if unix.Flock(fd, unix.LOCK_SH|unix.LOCK_NB) == nil {
			return true, nil
		}
		if !there() { // the cleanup locks a folder and moves it away at once
			return false, os.ErrNotExist
		}
		return false, nil
	})
	// a lock that stays is not the cleanup's (an app can lock its own folder), and keeps the cleanup away too
	if errors.Is(err, os.ErrNotExist) || !there() {
		closeFD(fd)
		return nil, false
	}
	return func() { closeFD(fd) }, true
}

// holdWait and holdEvery are how long, and how often, a hold asks for a lock that somebody else has.
const (
	holdWait  = 2 * time.Second
	holdEvery = 10 * time.Millisecond
)

// isAt says whether dir still names the folder open as fd: one that was removed and made again has a lock of its own.
func isAt(fd int, dir string) bool {
	var held, there unix.Stat_t
	return unix.Fstat(fd, &held) == nil && unix.Lstat(dir, &there) == nil && held.Dev == there.Dev && held.Ino == there.Ino
}

// receiptBytes is the most a copy's receipt may be: about 200 bytes for each file of the app.
const receiptBytes = 64 << 20

// holdsReceipt says whether the copy at dir is the one whose receipt has this sha256.
func holdsReceipt(dir, receipt string) bool {
	f, err := os.OpenFile(filepath.Join(dir, "receipt.json"), //nolint:gosec // a copy of this store's own
		os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	if st, statErr := f.Stat(); statErr != nil || !st.Mode().IsRegular() || st.Size() > receiptBytes {
		return false
	}
	sum := sha256.New()
	_, err = io.Copy(sum, io.LimitReader(f, receiptBytes))
	return err == nil && hex.EncodeToString(sum.Sum(nil)) == receipt
}
