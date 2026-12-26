//go:build linux

package saveddata

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// heldCache is a cache a phone's daemons use where it lies in the app's store, not in the phone's home (tools/frostline_mount.py
// HELD_CACHES, run.py hold_caches): the folder in the store, its place in a home, and the name in it that stays the home's own.
type heldCache struct{ kept, home, own string }

var heldCaches = []heldCache{ //nolint:gochecknoglobals // a fixed table
	{kept: "geo-cache/trustd", home: "home/private/var/protected/trustd", own: "private"},
	{kept: "geo-cache/GeoServices/Resources", home: "home/Library/Caches/GeoServices/Resources"},
}

// carryCaches gives the clone in stage the app's map and trust caches, so its first launch need not fetch them (about 115 MB). A home
// saved before phones used them in the store, or a running phone's, brought them along: they move to their place in the store. Else they
// are cloned from the store src ("" for none), whose phone does not run; one that changed meanwhile is left out, for a database torn in
// the middle is worse than none. A cache only: what goes wrong here, or would pass the limit, leaves that cache out and ends no copy.
func carryCaches(ctx context.Context, src, stage string, limit int64, report *ports.CloneReport) {
	for _, h := range heldCaches {
		if moved, err := moveCache(stage, h); moved || err != nil || src == "" {
			continue
		}
		dst, started := filepath.Join(stage, h.kept), time.Now()
		if limit > 0 && report.Bytes >= limit || !plainDir(src, h.kept) {
			continue
		}
		left := int64(0)
		if limit > 0 {
			left = limit - report.Bytes
		}
		parent, err := makeBelow(stage, filepath.Dir(h.kept))
		if err != nil {
			continue
		}
		closeFD(parent)
		got, err := cloneTree(ctx, filepath.Join(src, h.kept), dst, left)
		if err != nil || changedSince(src, h.kept, started) {
			_ = removeTree(dst)
			continue
		}
		report.Files, report.Bytes, report.MS = report.Files+got.Files, report.Bytes+got.Bytes, report.MS+got.MS
	}
}

// moveCache moves the cache h out of the clone's home to its place in the store. False when the home has none.
func moveCache(stage string, h heldCache) (bool, error) {
	top, err := openDirAt(unix.AT_FDCWD, stage)
	if err != nil {
		return false, err
	}
	defer closeFD(top)
	parts := strings.Split(h.home, "/")
	name := parts[len(parts)-1]
	above, err := descend(top, parts[:len(parts)-1]...)
	if err != nil {
		return false, nil //nolint:nilerr // no such folder in this home
	}
	defer closeFD(above)
	old, err := openDirAt(above, name)
	if err != nil {
		return false, nil //nolint:nilerr // the same
	}
	defer closeFD(old)
	entries, err := listDir(old)
	if err != nil {
		return false, err
	}
	if !slices.ContainsFunc(entries, func(e entry) bool { return e.name != h.own }) {
		return false, nil
	}
	keptAbove, err := makeBelow(stage, filepath.Dir(h.kept))
	if err != nil {
		return false, err
	}
	defer closeFD(keptAbove)
	if err = unix.Renameat(above, name, keptAbove, filepath.Base(h.kept)); err != nil {
		return false, fmt.Errorf("move %s: %w", h.kept, err)
	}
	if h.own == "" {
		return true, nil
	}
	again, err := ensureDirs(above, name)
	if err != nil {
		return true, err
	}
	defer closeFD(again)
	if err := unix.Renameat(old, h.own, again, h.own); err != nil && !errors.Is(err, unix.ENOENT) {
		return true, fmt.Errorf("move %s back: %w", h.own, err)
	}
	return true, nil
}

// makeBelow opens the folder rel of top, making what is missing.
func makeBelow(top, rel string) (int, error) {
	fd, err := openDirAt(unix.AT_FDCWD, top)
	if err != nil {
		return -1, err
	}
	defer closeFD(fd)
	return ensureDirs(fd, strings.Split(rel, "/")...)
}

// plainDir says whether rel is a folder of top with no link on the way.
func plainDir(top, rel string) bool {
	fd, err := openDirAt(unix.AT_FDCWD, top)
	if err != nil {
		return false
	}
	defer closeFD(fd)
	at, err := descend(fd, strings.Split(rel, "/")...)
	if err != nil {
		return false
	}
	closeFD(at)
	return true
}

// changedSince says whether the folder TOP/REL or anything below it changed at or after t (the kernel stamps with a clock a few ms
// behind), or cannot be read.
func changedSince(top, rel string, t time.Time) bool {
	fd, err := openDirAt(unix.AT_FDCWD, top)
	if err != nil {
		return true
	}
	defer closeFD(fd)
	at, err := descend(fd, strings.Split(rel, "/")...)
	if err != nil {
		return true
	}
	defer closeFD(at)
	return folderChanged(at, t.Add(-20*time.Millisecond).UnixNano())
}

func folderChanged(fd int, edge int64) bool {
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Ctim.Nano() >= edge {
		return true
	}
	entries, err := listDir(fd)
	if err != nil {
		return true
	}
	return slices.ContainsFunc(entries, func(e entry) bool {
		if e.mode&unix.S_IFMT != unix.S_IFDIR {
			return unix.Fstatat(fd, e.name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil || st.Ctim.Nano() >= edge
		}
		sub, err := openDirAt(fd, e.name)
		if err != nil {
			return true
		}
		defer closeFD(sub)
		return folderChanged(sub, edge)
	})
}
