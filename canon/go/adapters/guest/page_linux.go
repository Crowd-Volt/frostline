package guest

import (
	"context"
	"errors"
	"fmt"
	"os"
	"syscall"
	"time"

	"frostline/internal/sampler"
)

// MaxPageBytes bounds a page the host edits in place (a demand page is 4 KiB).
const MaxPageBytes = 64 << 10

// Ranges is a guest file the host keeps open to read ranges of while the guest appends to it (a ring the guest writes). Nothing read
// through it is trusted: the caller bounds and validates every byte.
type Ranges struct {
	file  *os.File
	inode Inode
	size  int64
}

// OpenRanges pins name in d (a regular file, one link, owned by the folder's account, on the folder's device, at most limit
// bytes) and opens that inode read-only, never the name again.
func (d *Directory) OpenRanges(ctx context.Context, name string, limit int64) (*Ranges, error) {
	if !validName(name) {
		return nil, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("open guest file: %w", err)
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return nil, fmt.Errorf("pin guest file: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release the path handle
	st, err := d.checkPage(fd, limit)
	if err != nil {
		return nil, err
	}
	readFD, err := reopenReadOnly(fd, syscall.Open)
	if err != nil {
		return nil, err
	}
	return &Ranges{file: os.NewFile(uintptr(readFD), name), inode: Inode{Device: uint64(st.Dev), Number: st.Ino}, size: st.Size}, nil
}

// ReadAt reads len(p) bytes at off: a short read is an error (the guest truncated the file).
func (r *Ranges) ReadAt(p []byte, off int64) error {
	if off < 0 || off+int64(len(p)) > r.size {
		return ErrTooLarge
	}
	n, err := r.file.ReadAt(p, off)
	if n != len(p) {
		return fmt.Errorf("%w: short read of guest file: %w", ErrChanged, err)
	}
	return nil
}

// Size is the file's size when it was opened; ReadAt refuses ranges past it.
func (r *Ranges) Size() int64 { return r.size }

// Close releases the file.
func (r *Ranges) Close() error { return r.file.Close() } //nolint:wrapcheck // plain close

// Same says whether name in d is still the inode r reads (the guest replaces it when its writer starts over).
func (r *Ranges) Same(ctx context.Context, d *Directory, name string) bool {
	if !validName(name) || ctx.Err() != nil {
		return false
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return false
	}
	defer syscall.Close(fd) //nolint:errcheck // release the path handle
	var st syscall.Stat_t
	return syscall.Fstat(fd, &st) == nil && uint64(st.Dev) == r.inode.Device && st.Ino == r.inode.Number
}

func (d *Directory) checkPage(fd int, limit int64) (*syscall.Stat_t, error) {
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		return nil, fmt.Errorf("inspect guest file: %w", err)
	}
	switch {
	case st.Mode&syscall.S_IFMT != syscall.S_IFREG:
		return nil, ErrNotRegular
	case st.Nlink != 1:
		return nil, ErrLink
	case st.Uid != d.uid:
		return nil, ErrOwner
	case uint64(st.Dev) != d.inode.Device:
		return nil, ErrEscape
	case st.Size < 0 || st.Size > limit:
		return nil, ErrTooLarge
	}
	return &st, nil
}

// EditPage edits a small page in d in place under its flock, the way frostline_demand.py writes display.demand: edit gets
// the page's first size bytes (zeros when the file is new or short) and changes them; they are written back at offset 0.
// The lock is tried without blocking for at most wait (any process that can open the page can hold its lock). create makes
// the page (size bytes) when it is missing. The file must be a regular file with one link owned by the folder's account.
func (d *Directory) EditPage(ctx context.Context, name string, size int, wait time.Duration, create bool, edit func([]byte)) error {
	if !validName(name) || size <= 0 || size > MaxPageBytes {
		return ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("edit guest page: %w", err)
	}
	fd, err := openAtFile(d.file, name, syscall.O_RDWR|syscall.O_NONBLOCK)
	if create && IsMissing(err) {
		fd, err = createBeneath(d.file, name)
		if err == nil {
			if _, werr := syscall.Pwrite(fd, make([]byte, size), 0); werr != nil {
				syscall.Close(fd) //nolint:errcheck,gosec // failed page
				return fmt.Errorf("make guest page: %w", werr)
			}
		}
	}
	if err != nil {
		return fmt.Errorf("open guest page: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // the close is the guest's CLOSE_WRITE wake
	if _, err := d.checkPage(fd, MaxPageBytes); err != nil {
		return err
	}
	// the guest holds the lock for a few stores; a blocking flock would let a guest that never lets go hold this call, so the
	// lock is tried again until wait runs out
	locking, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	var lockErr error
	lerr := sampler.Until(locking, sampler.Retry, 5*time.Millisecond, func(context.Context) (bool, error) {
		lockErr = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB)
		if lockErr != nil && !errors.Is(lockErr, syscall.EWOULDBLOCK) {
			return false, fmt.Errorf("guest page lock: %w", lockErr)
		}
		return lockErr == nil, nil
	})
	if lerr != nil {
		if ctx.Err() != nil {
			return fmt.Errorf("edit guest page: %w", ctx.Err())
		}
		return fmt.Errorf("%w: guest page lock: %w", ErrBusy, errors.Join(lerr, lockErr))
	}
	page := make([]byte, size)
	if _, err := syscall.Pread(fd, page, 0); err != nil {
		return fmt.Errorf("read guest page: %w", err)
	}
	edit(page)
	if n, err := syscall.Pwrite(fd, page, 0); err != nil || n != size {
		return fmt.Errorf("write guest page: %w", err)
	}
	return nil
}

// createBeneath makes name in the folder (0644, O_EXCL: never an existing name, never through a link).
func createBeneath(file *os.File, name string) (int, error) {
	path, err := syscall.BytePtrFromString(name)
	if err != nil {
		return -1, ErrEscape
	}
	conn, err := file.SyscallConn()
	if err != nil {
		return -1, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	fd, openErr := -1, error(nil)
	err = conn.Control(func(dir uintptr) {
		fd, openErr = openat2(int(dir), path, openHow{
			flags:   syscall.O_RDWR | syscall.O_NONBLOCK | syscall.O_CREAT | syscall.O_EXCL | syscall.O_CLOEXEC,
			mode:    0o644,
			resolve: resolveGuest,
		})
	})
	if err != nil {
		return -1, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	return fd, openErr
}
