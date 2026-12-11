package guest

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

// ErrExists means Publish found the name taken.
var ErrExists = errors.New("guest name already taken")

// MaxPublishBytes bounds one published file (an observer command line).
const MaxPublishBytes = 64 << 10

// Publish creates the file name in d with body, for the in-app observer to claim. The bytes are staged under a private
// random name made without following links, then renamed into place without replacing anything, so the observer never
// sees a partial command and a name the guest already placed is refused (ErrExists), never overwritten.
func (d *Directory) Publish(ctx context.Context, name string, body []byte) error {
	if !validName(name) || !utf8.Valid(body) || len(body) > MaxPublishBytes {
		return ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("publish guest file: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return fmt.Errorf("access guest directory descriptor: %w", err)
	}
	stage, err := d.stage(conn, body)
	if err != nil {
		return err
	}
	var renameErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		renameErr = unix.Renameat2(int(dir), stage, int(dir), name, unix.RENAME_NOREPLACE)
	}); ctlErr != nil {
		d.unlinkStage(conn, stage)
		return fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if renameErr != nil {
		d.unlinkStage(conn, stage)
		if errors.Is(renameErr, syscall.EEXIST) {
			return ErrExists
		}
		return fmt.Errorf("publish guest file: %w", renameErr)
	}
	return nil
}

// Swap puts body under name only while name is there, in one step (RENAME_EXCHANGE): the name is never missing in between,
// so an observer claiming names in order sees no gap, and a name it already claimed (renamed away) is not made again. It
// says whether name was there; the file it replaced is removed.
func (d *Directory) Swap(ctx context.Context, name string, body []byte) (bool, error) {
	if !validName(name) || !utf8.Valid(body) || len(body) > MaxPublishBytes {
		return false, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return false, fmt.Errorf("swap guest file: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return false, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	stage, err := d.stage(conn, body)
	if err != nil {
		return false, err
	}
	defer d.unlinkStage(conn, stage) // after the exchange it holds what name held
	var swapErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		swapErr = unix.Renameat2(int(dir), stage, int(dir), name, unix.RENAME_EXCHANGE)
	}); ctlErr != nil {
		return false, fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	switch {
	case swapErr == nil:
		return true, nil
	case errors.Is(swapErr, syscall.ENOENT):
		return false, nil
	}
	return false, fmt.Errorf("swap guest file: %w", swapErr)
}

// stage writes body under a private random name made without following links, and returns the name.
func (d *Directory) stage(conn syscall.RawConn, body []byte) (string, error) {
	stage := ".frostline-text-" + rand.Text()
	path, err := syscall.BytePtrFromString(stage)
	if err != nil {
		return "", ErrEscape
	}
	var fd int
	var openErr error
	if ctlErr := conn.Control(func(dir uintptr) {
		fd, openErr = openat2(int(dir), path, openHow{flags: syscall.O_WRONLY | syscall.O_CREAT | syscall.O_EXCL | syscall.O_CLOEXEC,
			mode: 0o600, resolve: resolveGuest})
	}); ctlErr != nil {
		return "", fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if openErr != nil {
		return "", fmt.Errorf("stage guest file: %w", openErr)
	}
	staged := os.NewFile(uintptr(fd), stage)
	_, writeErr := staged.Write(body)
	if closeErr := errors.Join(writeErr, staged.Close()); closeErr != nil {
		d.unlinkStage(conn, stage)
		return "", fmt.Errorf("stage guest file: %w", closeErr)
	}
	return stage, nil
}

func (d *Directory) unlinkStage(conn syscall.RawConn, stage string) {
	_ = conn.Control(func(dir uintptr) { _ = unix.Unlinkat(int(dir), stage, 0) })
}

// Remove unlinks name from d, whatever it is but a folder; a missing name is not an error. It never follows a link.
func (d *Directory) Remove(ctx context.Context, name string) error {
	if !validName(name) {
		return ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("remove guest file: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var removeErr error
	if ctlErr := conn.Control(func(dir uintptr) { removeErr = unix.Unlinkat(int(dir), name, 0) }); ctlErr != nil {
		return fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if removeErr != nil && !errors.Is(removeErr, syscall.ENOENT) {
		return fmt.Errorf("remove guest file: %w", removeErr)
	}
	return nil
}

// Exists says whether name is there, of any type (a link or a folder counts: a name the guest took is taken). It never
// follows a link.
func (d *Directory) Exists(ctx context.Context, name string) (bool, error) {
	if !validName(name) {
		return false, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return false, fmt.Errorf("check guest name: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return false, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var statErr error
	var st unix.Stat_t
	if ctlErr := conn.Control(func(dir uintptr) {
		statErr = unix.Fstatat(int(dir), name, &st, unix.AT_SYMLINK_NOFOLLOW)
	}); ctlErr != nil {
		return false, fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	switch {
	case statErr == nil:
		return true, nil
	case errors.Is(statErr, syscall.ENOENT):
		return false, nil
	default:
		return false, fmt.Errorf("check guest name: %w", statErr)
	}
}

// ListMatching returns the names that start with prefix and end with suffix, in the folder's order, however many other entries the folder holds (a frames folder gathers one reply per command). At most
// keep names are returned; more than that is ErrTooLarge. A name that is not a plain name is skipped.
func (d *Directory) ListMatching(ctx context.Context, prefix, suffix string, keep int) ([]string, error) {
	if keep <= 0 || keep > maxDirectoryEntries {
		return nil, ErrTooLarge
	}
	fd, err := openAtFile(d.file, ".", syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NONBLOCK)
	if err != nil {
		return nil, fmt.Errorf("open pinned guest directory for listing: %w", err)
	}
	file := os.NewFile(uintptr(fd), ".")
	defer file.Close() //nolint:errcheck // read only
	var out []string
	for {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return nil, fmt.Errorf("list guest directory: %w", ctxErr)
		}
		names, readErr := file.Readdirnames(512)
		for _, name := range names {
			if strings.HasPrefix(name, prefix) && strings.HasSuffix(name, suffix) && validName(name) {
				if len(out) == keep {
					return nil, ErrTooLarge
				}
				out = append(out, name)
			}
		}
		if errors.Is(readErr, io.EOF) {
			break
		}
		if readErr != nil {
			return nil, fmt.Errorf("list guest directory: %w", readErr)
		}
	}
	return out, nil
}
