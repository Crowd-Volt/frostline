//go:build linux

package appstore

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

const (
	pushTempMax   = 128 // the deepest old tree a swap removes
	resolveBeyond = unix.RESOLVE_BENEATH | unix.RESOLVE_NO_MAGICLINKS | unix.RESOLVE_NO_SYMLINKS
	// resolveTree is what the folders a push writes into or removes are opened with: the same, and never across a mount.
	resolveTree = resolveBeyond | unix.RESOLVE_NO_XDEV
)

var (
	pushTempRE       = regexp.MustCompile(`^\.frostline-push-[0-9a-f]{32}$`)
	errPushWantFile  = errors.New("push-file destination must be a regular file")
	errPushWantDir   = errors.New("push-file destination must be a directory")
	errPushQuarantin = errors.New("invalid quarantined push file")
	errPushLimit     = errors.New("push directory exceeds the entry or depth limit")
	errPushSwapped   = errors.New("staged push directory changed")
	errPushOldOwner  = errors.New("old push directory has an unexpected owner")
	errPushOldLimit  = errors.New("old push destination exceeds the cleanup limit")
	errPushOldMoved  = errors.New("old push directory changed during cleanup")
	errPushStoreKind = errors.New("saved app store must be a directory")
	errPushHomeKind  = errors.New("saved app home must be a directory")
	errPushLock      = errors.New("saved app store lock must be a private regular file")
)

// openAt is open_beneath: the path under dir, never through a link and never out of it.
func openAt(dir int, rel string, flags int, mode uint32) (int, error) {
	return openResolving(dir, rel, flags, mode, resolveBeyond)
}

// openTree is openAt that also refuses to cross a mount: the folders a push fills and the old trees it removes.
func openTree(dir int, rel string, flags int, mode uint32) (int, error) {
	return openResolving(dir, rel, flags, mode, resolveTree)
}

func openResolving(dir int, rel string, flags int, mode uint32, resolve uint64) (int, error) {
	how := &unix.OpenHow{Flags: uint64(flags | unix.O_CLOEXEC), Resolve: resolve} //nolint:gosec // flag bits
	if flags&unix.O_CREAT != 0 {
		how.Mode = uint64(mode)
	}
	for {
		fd, err := unix.Openat2(dir, rel, how)
		if errors.Is(err, unix.EINTR) {
			continue
		}
		if err != nil {
			return -1, fmt.Errorf("open %s: %w", rel, err)
		}
		return fd, nil
	}
}

func closeFD(fd int) { _ = unix.Close(fd) }

// openHome opens home (a path under base) by the pinned folder base, so no link on the way leads out of it.
func openHome(base, home string) (int, error) {
	resolved, err := filepath.EvalSymlinks(base)
	if err != nil {
		return -1, fmt.Errorf("resolve %s: %w", base, err)
	}
	ceiling, err := unix.Open(resolved, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("open %s: %w", resolved, err)
	}
	defer closeFD(ceiling)
	rel, err := filepath.Rel(resolved, home)
	if err != nil || rel == ".." || strings.HasPrefix(rel, "../") {
		rel, err = filepath.Rel(base, home)
		if err != nil {
			return -1, fmt.Errorf("home outside its base: %w", err)
		}
	}
	return openAt(ceiling, rel, unix.O_PATH|unix.O_DIRECTORY, 0)
}

// existing reports whether name is in parent, and refuses what is there when it is not the kind of thing the push replaces.
func existing(parent int, name string, dir bool) (bool, error) {
	var st unix.Stat_t
	if err := unix.Fstatat(parent, name, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		if errors.Is(err, unix.ENOENT) {
			return false, nil
		}
		return false, fmt.Errorf("inspect %s: %w", name, err)
	}
	switch {
	case dir && st.Mode&unix.S_IFMT != unix.S_IFDIR:
		return false, errPushWantDir
	case !dir && st.Mode&unix.S_IFMT != unix.S_IFREG:
		return false, errPushWantFile
	}
	return true, nil
}

// preflight refuses a destination that holds the wrong kind of thing (frostline_core._preflight_push_destination). A first
// missing parent is made when the write comes.
func preflight(base, home, rel string, dir bool) error {
	homeFD, err := openHome(base, home)
	if err != nil {
		return err
	}
	defer closeFD(homeFD)
	parent, err := openAt(homeFD, filepath.Dir(rel), unix.O_PATH|unix.O_DIRECTORY, 0)
	if errors.Is(err, unix.ENOENT) {
		return nil
	}
	if err != nil {
		return err
	}
	defer closeFD(parent)
	_, err = existing(parent, filepath.Base(rel), dir)
	return err
}

// openParent opens the folder rel lands in, making each missing one on the way as a private folder.
func openParent(base, home, rel string) (int, error) {
	parent, err := openHome(base, home)
	if err != nil {
		return -1, err
	}
	parts := strings.Split(rel, "/")
	for _, part := range parts[:len(parts)-1] {
		if mkErr := unix.Mkdirat(parent, part, 0o700); mkErr != nil && !errors.Is(mkErr, unix.EEXIST) {
			closeFD(parent)
			return -1, fmt.Errorf("make %s: %w", part, mkErr)
		}
		child, openErr := openAt(parent, part, unix.O_PATH|unix.O_DIRECTORY, 0)
		closeFD(parent)
		if openErr != nil {
			return -1, openErr
		}
		parent = child
	}
	return parent, nil
}

func tempName() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", fmt.Errorf("random name: %w", err)
	}
	return ".frostline-push-" + hex.EncodeToString(b[:]), nil
}

// writeData is _write_push_data: src copied into a new file name of parent (never over anything), mode 0644, and gone again if
// the copy fails. src must be a regular file of ours, nothing else links to it, and at most 64 MiB.
func writeData(src string, parent int, name string) (int64, error) {
	fd, err := openAt(parent, name, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW, 0o600)
	if err != nil {
		return 0, err
	}
	out := os.NewFile(uintptr(fd), name)
	size, err := copyData(src, out)
	if closeErr := out.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		_ = unix.Unlinkat(parent, name, 0)
		return 0, err
	}
	return size, nil
}

func copyData(src string, out *os.File) (int64, error) {
	in, err := os.OpenFile(src, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0) //nolint:gosec // a staged file of ours
	if err != nil {
		return 0, fmt.Errorf("open the staged file: %w", err)
	}
	defer func() { _ = in.Close() }()
	var st unix.Stat_t
	if err = unix.Fstat(int(in.Fd()), &st); err != nil { //nolint:gosec // a descriptor
		return 0, fmt.Errorf("inspect the staged file: %w", err)
	}
	if st.Mode&unix.S_IFMT != unix.S_IFREG || int(st.Uid) != os.Getuid() || st.Nlink != 1 || st.Size > pushMaxBytes {
		return 0, errPushQuarantin
	}
	if _, err = io.Copy(out, in); err != nil {
		return 0, fmt.Errorf("copy the file: %w", err)
	}
	if err = out.Chmod(0o644); err != nil {
		return 0, fmt.Errorf("set the mode: %w", err)
	}
	var after unix.Stat_t
	if err = unix.Fstat(int(out.Fd()), &after); err != nil { //nolint:gosec // a descriptor
		return 0, fmt.Errorf("inspect the copy: %w", err)
	}
	return after.Size, nil
}

// reap removes the leftovers of a push that was killed (.frostline-push-<32 hex>), under the saved-data lock.
func reap(parent int) {
	dir, err := unix.Openat(parent, ".", unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	f := os.NewFile(uintptr(dir), ".")
	defer func() { _ = f.Close() }()
	names, err := f.Readdirnames(-1)
	if err != nil {
		return
	}
	for _, name := range names {
		if !pushTempRE.MatchString(name) {
			continue
		}
		var st unix.Stat_t
		if unix.Fstatat(parent, name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil {
			continue
		}
		switch st.Mode & unix.S_IFMT {
		case unix.S_IFDIR:
			remaining := treeCap
			_ = removeTree(parent, name, 0, &remaining)
		case unix.S_IFREG:
			_ = unix.Unlinkat(parent, name, 0)
		}
	}
}

// copyFile is _copy_pushed_file: the file lands as a hidden temporary beside its destination, then by one rename.
func copyFile(src, base, home, rel string) (files, size int64, err error) {
	parent, err := openParent(base, home, rel)
	if err != nil {
		return 0, 0, err
	}
	defer closeFD(parent)
	reap(parent)
	temp, err := tempName()
	if err != nil {
		return 0, 0, err
	}
	size, err = writeData(src, parent, temp)
	if err != nil {
		return 0, 0, err
	}
	defer func() { _ = unix.Unlinkat(parent, temp, 0) }()
	name := filepath.Base(rel)
	exists, err := existing(parent, name, false)
	if err != nil {
		return 0, 0, err
	}
	flags := uint(unix.RENAME_NOREPLACE)
	if exists {
		flags = 0
	}
	if err = unix.Renameat2(parent, temp, parent, name, flags); err != nil {
		return 0, 0, fmt.Errorf("publish %s: %w", name, err)
	}
	return 1, size, nil
}

// copyTree is _copy_pushed_tree: a complete folder is staged beside its destination and swapped in by one exchange.
func copyTree(src, base, home, rel string) (files, size int64, err error) {
	parent, err := openParent(base, home, rel)
	if err != nil {
		return 0, 0, err
	}
	defer closeFD(parent)
	reap(parent)
	temp, err := tempName()
	if err != nil {
		return 0, 0, err
	}
	if err = unix.Mkdirat(parent, temp, 0o700); err != nil {
		return 0, 0, fmt.Errorf("make the staging folder: %w", err)
	}
	remaining := treeCap
	defer func() { _ = removeTree(parent, temp, 0, &remaining) }() // after the swap, temp holds the old tree
	staged, err := openAt(parent, temp, unix.O_PATH|unix.O_DIRECTORY, 0)
	if err != nil {
		return 0, 0, err
	}
	defer closeFD(staged)
	copied := treeCap
	files, size, err = populate(src, staged, 0, &copied)
	if err != nil {
		return 0, 0, err
	}
	var a, b unix.Stat_t
	if unix.Fstat(staged, &a) != nil || unix.Fstatat(parent, temp, &b, unix.AT_SYMLINK_NOFOLLOW) != nil || a.Dev != b.Dev || a.Ino != b.Ino {
		return 0, 0, errPushSwapped
	}
	name := filepath.Base(rel)
	exists, err := existing(parent, name, true)
	if err != nil {
		return 0, 0, err
	}
	flags := uint(unix.RENAME_NOREPLACE)
	if exists {
		flags = unix.RENAME_EXCHANGE
	}
	if err = unix.Renameat2(parent, temp, parent, name, flags); err != nil {
		return 0, 0, fmt.Errorf("publish %s: %w", name, err)
	}
	return files, size, nil
}

// populate is _copy_push_entries: the staged folder's regular files and folders copied into dest.
func populate(src string, dest, depth int, remaining *int) (files, size int64, err error) {
	if depth > treeDepth {
		return 0, 0, errPushLimit
	}
	entries, err := os.ReadDir(src)
	if err != nil {
		return 0, 0, fmt.Errorf("list the staged folder: %w", err)
	}
	for _, e := range entries {
		if *remaining--; *remaining < 0 {
			return 0, 0, errPushLimit
		}
		path := filepath.Join(src, e.Name())
		switch {
		case e.IsDir():
			if err = unix.Mkdirat(dest, e.Name(), 0o700); err != nil {
				return 0, 0, fmt.Errorf("make %s: %w", e.Name(), err)
			}
			child, openErr := openTree(dest, e.Name(), unix.O_PATH|unix.O_DIRECTORY, 0)
			if openErr != nil {
				return 0, 0, openErr
			}
			f, n, subErr := populate(path, child, depth+1, remaining)
			closeFD(child)
			if subErr != nil {
				return 0, 0, subErr
			}
			files, size = files+f, size+n
		case e.Type().IsRegular():
			n, writeErr := writeData(path, dest, e.Name())
			if writeErr != nil {
				return 0, 0, writeErr
			}
			files, size = files+1, size+n
		default:
			return 0, 0, errPushNonRegule
		}
	}
	return files, size, nil
}

// removeTree is _remove_push_tree: the folder name of parent with everything in it, one folder at a time through descriptors,
// never across a mount or a link, only what is ours.
func removeTree(parent int, name string, depth int, remaining *int) error {
	if depth > pushTempMax {
		return errPushOldLimit
	}
	fd, err := openTree(parent, name, unix.O_RDONLY|unix.O_DIRECTORY, 0)
	if err != nil {
		return err
	}
	dir := os.NewFile(uintptr(fd), name)
	defer func() { _ = dir.Close() }()
	var st unix.Stat_t
	if err = unix.Fstat(fd, &st); err != nil {
		return fmt.Errorf("inspect %s: %w", name, err)
	}
	if int(st.Uid) != os.Getuid() {
		return errPushOldOwner
	}
	if st.Mode&unix.S_IWUSR == 0 {
		if err = unix.Fchmod(fd, 0o700); err != nil {
			return fmt.Errorf("make %s writable: %w", name, err)
		}
	}
	names, err := dir.Readdirnames(-1)
	if err != nil {
		return fmt.Errorf("list %s: %w", name, err)
	}
	for _, entry := range names {
		if *remaining--; *remaining < 0 {
			return errPushOldLimit
		}
		var child unix.Stat_t
		if unix.Fstatat(fd, entry, &child, unix.AT_SYMLINK_NOFOLLOW) != nil {
			continue
		}
		if child.Mode&unix.S_IFMT == unix.S_IFDIR {
			if rmErr := removeTree(fd, entry, depth+1, remaining); rmErr != nil {
				return rmErr
			}
			continue
		}
		if err = unix.Unlinkat(fd, entry, 0); err != nil && !errors.Is(err, unix.ENOENT) {
			return fmt.Errorf("remove %s: %w", entry, err)
		}
	}
	var again unix.Stat_t
	if unix.Fstatat(parent, name, &again, unix.AT_SYMLINK_NOFOLLOW) != nil || again.Dev != st.Dev || again.Ino != st.Ino {
		return errPushOldMoved
	}
	if err = unix.Unlinkat(parent, name, unix.AT_REMOVEDIR); err != nil {
		return fmt.Errorf("remove %s: %w", name, err)
	}
	return nil
}

// storeParent opens STATE/appdata/KEY (the folder holding the app's store and its lock), making each missing folder private and
// leaving each at 0700 (frostline_core._private_push_store_parent).
func storeParent(state, store string) (int, error) {
	resolved, err := filepath.EvalSymlinks(state)
	if err != nil {
		return -1, fmt.Errorf("resolve the state folder: %w", err)
	}
	fd, err := unix.Open(resolved, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("open the state folder: %w", err)
	}
	rel, err := filepath.Rel(state, filepath.Dir(store))
	if err != nil {
		closeFD(fd)
		return -1, fmt.Errorf("store outside the state folder: %w", err)
	}
	for _, part := range strings.Split(rel, "/") {
		if mkErr := unix.Mkdirat(fd, part, 0o700); mkErr != nil && !errors.Is(mkErr, unix.EEXIST) {
			closeFD(fd)
			return -1, fmt.Errorf("make %s: %w", part, mkErr)
		}
		child, openErr := openAt(fd, part, unix.O_RDONLY|unix.O_DIRECTORY, 0)
		closeFD(fd)
		if openErr != nil {
			return -1, openErr
		}
		fd = child
		if chErr := unix.Fchmod(fd, 0o700); chErr != nil {
			closeFD(fd)
			return -1, fmt.Errorf("make %s private: %w", part, chErr)
		}
	}
	return fd, nil
}

// lockStore takes the app's saved-data lock (appdata.store_lock with a parent descriptor): an exclusive flock of
// .BUNDLE.lock, a private file of ours that outlives the store being renamed or removed.
func lockStore(ctx context.Context, parent int, bundle string) (release func(), err error) {
	fd, err := openAt(parent, "."+bundle+".lock", unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0o600)
	if err != nil {
		return nil, err
	}
	var st unix.Stat_t
	if err = unix.Fstat(fd, &st); err != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || int(st.Uid) != os.Getuid() || st.Nlink != 1 {
		closeFD(fd)
		return nil, errPushLock
	}
	for {
		if err = unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB); err == nil {
			return func() { closeFD(fd) }, nil
		}
		if !errors.Is(err, unix.EWOULDBLOCK) {
			closeFD(fd)
			return nil, fmt.Errorf("lock the saved data: %w", err)
		}
		select {
		case <-ctx.Done():
			closeFD(fd)
			return nil, fmt.Errorf("lock the saved data: %w", ctx.Err())
		case <-time.After(50 * time.Millisecond):
		}
	}
}

// ensureHome makes the app's store and its home when they are not there (never over something that is not a folder).
func ensureHome(parent int, bundle string) error {
	if err := unix.Mkdirat(parent, bundle, 0o700); err != nil && !errors.Is(err, unix.EEXIST) {
		return fmt.Errorf("make the saved store: %w", err)
	}
	var st unix.Stat_t
	if err := unix.Fstatat(parent, bundle, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil || st.Mode&unix.S_IFMT != unix.S_IFDIR {
		return errPushStoreKind
	}
	store, err := openAt(parent, bundle, unix.O_PATH|unix.O_DIRECTORY, 0)
	if err != nil {
		return err
	}
	defer closeFD(store)
	if err = unix.Mkdirat(store, "home", 0o700); err != nil && !errors.Is(err, unix.EEXIST) {
		return fmt.Errorf("make the saved home: %w", err)
	}
	if unix.Fstatat(store, "home", &st, unix.AT_SYMLINK_NOFOLLOW) != nil || st.Mode&unix.S_IFMT != unix.S_IFDIR {
		return errPushHomeKind
	}
	return nil
}

// Publish writes each target to the saved home, and to the running one when homes names it. A destination that cannot be
// written is a refusal of the caller's: "cannot write push-file destination: <why>".
func (st *pushStaged) Publish(ctx context.Context, homes ports.PushHomes, targets []ports.PushTarget) ([]ports.PushWrote, error) {
	wrote, err := st.publish(ctx, homes, targets)
	if err != nil && ctx.Err() == nil {
		return nil, &ports.AppError{Class: "usage", What: "cannot write push-file destination: " + detail(err), Next: "frostline help push-file"}
	}
	return wrote, err
}

func (st *pushStaged) publish(ctx context.Context, homes ports.PushHomes, targets []ports.PushTarget) ([]ports.PushWrote, error) {
	live := ""
	if homes.Live != "" {
		live = filepath.Join(homes.Live, "Users", "runner")
		for _, t := range targets {
			if err := preflight(filepath.Dir(homes.Live), live, t.Rel, t.Dir); err != nil {
				return nil, err
			}
		}
	}
	parent, err := storeParent(st.state, homes.Store)
	if err != nil {
		return nil, err
	}
	defer closeFD(parent)
	bundle := filepath.Base(homes.Store)
	unlock, err := lockStore(ctx, parent, bundle)
	if err != nil {
		return nil, err
	}
	defer unlock()
	saved := filepath.Join(homes.Store, "home")
	for _, t := range targets {
		if err = preflight(st.state, saved, t.Rel, t.Dir); err != nil && !errors.Is(err, unix.ENOENT) {
			return nil, err
		}
	}
	wrote := make([]ports.PushWrote, len(targets))
	for i, t := range targets {
		src := st.source(t.Entry)
		write := copyFile
		if t.Dir {
			write = copyTree
		}
		if homeErr := ensureHome(parent, bundle); homeErr != nil {
			return wrote[:i], homeErr
		}
		files, size, err := write(src, st.state, saved, t.Rel)
		if err != nil {
			return wrote[:i], err
		}
		wrote[i] = ports.PushWrote{Files: files, Bytes: size, Saved: true}
		if live == "" {
			continue
		}
		if files, size, err = write(src, filepath.Dir(homes.Live), live, t.Rel); err != nil {
			return wrote[:i], err
		}
		wrote[i].Files, wrote[i].Bytes, wrote[i].Running = files, size, true
	}
	return wrote, nil
}

// detail is the words of a failed write: the system's own for an errno, the error's for the push's own refusals.
func detail(err error) string {
	var errno syscall.Errno
	if errors.As(err, &errno) {
		text := errno.Error()
		return strings.ToUpper(text[:1]) + text[1:]
	}
	return err.Error()
}
