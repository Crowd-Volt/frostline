package guest

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// Watch wakes a reader when something is created in, or moved into, a pinned guest directory, so a reply is read when
// it is there and nothing polls. Make it before the request is published: an event that happened after Watch returned
// is never lost, and one that happened before is found by reading the file once.
type Watch struct{ file *os.File }

// Watch starts watching d for new and finished files.
func (d *Directory) Watch() (*Watch, error) {
	fd, err := unix.InotifyInit1(unix.IN_NONBLOCK | unix.IN_CLOEXEC)
	if err != nil {
		return nil, fmt.Errorf("watch guest directory: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		_ = syscall.Close(fd)
		return nil, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var addErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		// the directory is the one this descriptor holds: /proc/self/fd/N is its magic link, resolved here only
		_, addErr = unix.InotifyAddWatch(fd, "/proc/self/fd/"+strconv.Itoa(int(dir)), unix.IN_CREATE|unix.IN_MOVED_TO|unix.IN_CLOSE_WRITE)
	}); ctlErr != nil || addErr != nil {
		_ = syscall.Close(fd)
		return nil, fmt.Errorf("watch guest directory: %w", errors.Join(ctlErr, addErr))
	}
	return &Watch{file: os.NewFile(uintptr(fd), "inotify")}, nil
}

// Wait blocks until the directory changes (then returns nil) or ctx ends (then its error). One wake can cover several
// changes; the caller reads what it waits for and waits again.
func (w *Watch) Wait(ctx context.Context) error {
	stop := context.AfterFunc(ctx, func() { _ = w.file.SetReadDeadline(time.Unix(1, 0)) })
	defer stop()
	var buf [4096]byte
	_, err := w.file.Read(buf[:])
	if ctxErr := ctx.Err(); ctxErr != nil {
		return fmt.Errorf("wait for guest directory: %w", ctxErr)
	}
	if err != nil {
		return fmt.Errorf("wait for guest directory: %w", err)
	}
	return nil
}

// Close ends the watch.
func (w *Watch) Close() error {
	if err := w.file.Close(); err != nil {
		return fmt.Errorf("close guest watch: %w", err)
	}
	return nil
}
