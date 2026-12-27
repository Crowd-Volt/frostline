package guest

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"syscall"

	"golang.org/x/sys/unix"
)

// An inbox is a folder the host fills for a guest helper to take in (`device media add`'s /frames/media-in): the host makes it,
// writes each file once under a private name and renames it in, and removes it again by names. Nothing here follows a link the
// guest placed, and nothing reuses a name the guest took.

// MakeFolder makes the folder name in d, owner-only, and pins it. A name already there, of any type, is ErrExists.
func (d *Directory) MakeFolder(ctx context.Context, name string) (*Directory, error) {
	if !validName(name) {
		return nil, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("make guest folder: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var mkdirErr error
	if ctlErr := conn.Control(func(dir uintptr) { mkdirErr = unix.Mkdirat(int(dir), name, 0o700) }); ctlErr != nil {
		return nil, fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if errors.Is(mkdirErr, syscall.EEXIST) {
		return nil, ErrExists
	}
	if mkdirErr != nil {
		return nil, fmt.Errorf("make guest folder: %w", mkdirErr)
	}
	return pinGuestDirectory(ctx, d.file, name, d.uid)
}

// Written is a file PublishFrom wrote, still open on the writer's own descriptor. A tmpfs page is charged to the writer until it
// is freed, and the guest can link or rename the file to keep it: Release empties it through that descriptor, so whatever name
// the guest gave it, its bytes stop counting against the writer.
type Written struct {
	file *os.File
	Size int64
}

// Release empties the file and closes it. Releasing twice, or a nil Written, is nothing.
func (w *Written) Release() error {
	if w == nil || w.file == nil {
		return nil
	}
	err := errors.Join(w.file.Truncate(0), w.file.Close())
	w.file = nil
	if err != nil {
		return fmt.Errorf("release guest file: %w", err)
	}
	return nil
}

// Keep closes the file and leaves it as it is: a file the device goes on reading.
func (w *Written) Keep() error {
	if w == nil || w.file == nil {
		return nil
	}
	err := w.file.Close()
	w.file = nil
	if err != nil {
		return fmt.Errorf("close guest file: %w", err)
	}
	return nil
}

// PublishFrom is Publish for bytes of any kind: at most limit bytes of src, staged under a private random name made without
// following links, then renamed to name without replacing anything (ErrExists). More than limit is ErrTooLarge; a failed write
// is emptied and leaves no name behind. The caller Releases what it returns.
func (d *Directory) PublishFrom(ctx context.Context, name string, src io.Reader, limit int64) (*Written, error) {
	if !validName(name) || limit <= 0 {
		return nil, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("publish guest file: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	stage := ".frostline-in-" + rand.Text()
	path, err := syscall.BytePtrFromString(stage)
	if err != nil {
		return nil, ErrEscape
	}
	var fd int
	var openErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		fd, openErr = openat2(int(dir), path, openHow{flags: syscall.O_WRONLY | syscall.O_CREAT | syscall.O_EXCL | syscall.O_CLOEXEC,
			mode: 0o600, resolve: resolveGuest})
	}); ctlErr != nil {
		return nil, fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if openErr != nil {
		return nil, fmt.Errorf("stage guest file: %w", openErr)
	}
	out := &Written{file: os.NewFile(uintptr(fd), stage)}
	drop := func() { _ = out.Release(); d.unlinkStage(conn, stage) } // the guest may have linked the stage: empty it first
	written, copyErr := io.Copy(out.file, io.LimitReader(contextReader{ctx, src}, limit+1))
	if copyErr == nil && written > limit {
		copyErr = ErrTooLarge
	}
	if copyErr != nil {
		drop()
		return nil, fmt.Errorf("stage guest file: %w", copyErr)
	}
	var renameErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		renameErr = unix.Renameat2(int(dir), stage, int(dir), name, unix.RENAME_NOREPLACE)
	}); ctlErr != nil {
		drop()
		return nil, fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if renameErr != nil {
		drop()
		if errors.Is(renameErr, syscall.EEXIST) {
			return nil, ErrExists
		}
		return nil, fmt.Errorf("publish guest file: %w", renameErr)
	}
	out.Size = written
	return out, nil
}

// Free is the bytes an unprivileged writer may still put on the pinned folder's file system.
func (d *Directory) Free() (int64, error) {
	var st unix.Statfs_t
	if err := unix.Fstatfs(int(d.file.Fd()), &st); err != nil {
		return 0, fmt.Errorf("free space of guest folder: %w", err)
	}
	return int64(st.Bavail) * st.Bsize, nil //nolint:gosec // a file system's free blocks fit an int64
}

// contextReader stops a long copy when its call is cut off.
type contextReader struct {
	ctx context.Context //nolint:containedctx // one copy's reader
	src io.Reader
}

func (r contextReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, fmt.Errorf("copy into guest file: %w", err)
	}
	return r.src.Read(p) //nolint:wrapcheck // io.EOF unchanged
}

// RemoveFolder empties and removes the folder name of d by names: at most keep entries are removed (more is ErrTooLarge), a
// link is removed and never followed, and a folder inside is never entered, so it leaves name in place (an error). A link or a
// file at name itself is removed, never followed. A missing name is not an error.
func (d *Directory) RemoveFolder(ctx context.Context, name string, keep int) error {
	inbox, err := pinGuestDirectory(ctx, d.file, name, d.uid)
	if IsMissing(err) {
		return nil
	}
	if errors.Is(err, ErrLink) || errors.Is(err, syscall.ENOTDIR) || errors.Is(err, syscall.ELOOP) {
		if err = d.Remove(ctx, name); IsMissing(err) {
			return nil
		}
		return err
	}
	if err != nil {
		return err
	}
	names, err := inbox.ListMatching(ctx, "", "", keep)
	for _, entry := range names {
		err = errors.Join(err, inbox.Remove(ctx, entry))
	}
	err = errors.Join(err, inbox.Close())
	if err != nil {
		return err
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var rmErr error
	if ctlErr := conn.Control(func(dir uintptr) { rmErr = unix.Unlinkat(int(dir), name, unix.AT_REMOVEDIR) }); ctlErr != nil {
		return fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if rmErr != nil && !errors.Is(rmErr, syscall.ENOENT) {
		return fmt.Errorf("remove guest folder: %w", rmErr)
	}
	return nil
}
