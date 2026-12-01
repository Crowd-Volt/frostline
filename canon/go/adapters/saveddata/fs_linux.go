//go:build linux

// Package saveddata is ports.SavedData on a Linux host: the saved app data under the state folder (appdata/KEY/BUNDLE/home), a
// member's named snapshots of it (appdata-snapshots/MEMBER/NAME), and the clone, erase and listing that act on them. A home is
// written by the app, so no operation here follows a link in it: every entry is reached from the descriptor of the folder that
// holds it, with O_NOFOLLOW.
package saveddata

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/lockwait"
)

const (
	dirFlags = unix.O_RDONLY | unix.O_DIRECTORY | unix.O_NOFOLLOW | unix.O_CLOEXEC
	metaMax  = 1 << 20
)

var errLock = errors.New("the saved data's lock file is not ours")

// openDirAt opens the folder name of parent (an absolute path when parent is unix.AT_FDCWD), never through a link.
func openDirAt(parent int, name string) (int, error) {
	fd, err := unix.Openat(parent, name, dirFlags, 0)
	if err != nil {
		return -1, fmt.Errorf("open %s: %w", name, err)
	}
	return fd, nil
}

func closeFD(fd int) {
	if fd >= 0 {
		_ = unix.Close(fd)
	}
}

type entry struct {
	name string
	mode uint32
}

// listDir is the entries of the folder fd with the kind each one is (never following a link), sorted by name.
func listDir(fd int) ([]entry, error) {
	dup, err := unix.Dup(fd)
	if err != nil {
		return nil, fmt.Errorf("list a folder: %w", err)
	}
	f := os.NewFile(uintptr(dup), "dir") //nolint:gosec // a descriptor
	defer func() { _ = f.Close() }()
	names, err := f.Readdirnames(-1)
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("list a folder: %w", err)
	}
	slices.Sort(names)
	out := make([]entry, 0, len(names))
	for _, name := range names {
		var st unix.Stat_t
		if err := unix.Fstatat(fd, name, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
			continue // gone meanwhile
		}
		out = append(out, entry{name: name, mode: st.Mode & unix.S_IFMT})
	}
	return out, nil
}

// readMeta reads the meta.json of the folder parent: a regular file, at most metaMax bytes, never through a link.
func readMeta(parent int) ([]byte, error) {
	const name = "meta.json"
	fd, err := unix.Openat(parent, name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", name, err)
	}
	f := os.NewFile(uintptr(fd), name) //nolint:gosec // a descriptor
	defer func() { _ = f.Close() }()
	var st unix.Stat_t
	if serr := unix.Fstat(fd, &st); serr != nil || st.Mode&unix.S_IFMT != unix.S_IFREG {
		return nil, fmt.Errorf("%s is not a regular file", name)
	}
	data, err := io.ReadAll(io.LimitReader(f, metaMax+1))
	if err != nil || len(data) > metaMax {
		return nil, fmt.Errorf("%s is unreadable or too big", name)
	}
	return data, nil
}

// lockAt takes the lock of the entry name in the folder parent: a flock on .NAME.lock, a private file of ours that outlives the
// entry being renamed or removed (appdata.store_lock). It waits until ctx ends.
func lockAt(ctx context.Context, parent int, name string, shared bool) (release func(), err error) {
	fd, err := unix.Openat(parent, "."+name+".lock", unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open the lock of %s: %w", name, err)
	}
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || int(st.Uid) != os.Getuid() || st.Nlink != 1 {
		closeFD(fd)
		return nil, errLock
	}
	how := unix.LOCK_EX
	if shared {
		how = unix.LOCK_SH
	}
	return waitFlock(ctx, fd, how, 0)
}

// waitFlock takes the flock how on fd, woken by the holder letting go (no polling), until ctx ends or, when within is not zero, that
// long has passed (errBusy). It owns fd: a failure closes it, success returns what closes it.
func waitFlock(ctx context.Context, fd, how int, within time.Duration) (func(), error) {
	file := os.NewFile(uintptr(fd), "lock") //nolint:gosec // a descriptor we opened
	var err error
	if within > 0 {
		err = lockwait.Within(ctx, file, how, within)
	} else {
		err = lockwait.File(ctx, file, how)
	}
	switch {
	case err == nil:
		return func() { _ = file.Close() }, nil
	case errors.Is(err, lockwait.ErrTimeout):
		_ = file.Close()
		return nil, errBusy
	}
	_ = file.Close()
	return nil, fmt.Errorf("lock: %w", err)
}

var errBusy = errors.New("the lock is held")
