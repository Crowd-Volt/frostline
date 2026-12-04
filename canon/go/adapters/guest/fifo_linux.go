package guest

import (
	"context"
	"errors"
	"fmt"
	"syscall"

	"golang.org/x/sys/unix"
)

// ErrNoReader means nothing is there to read what would be written: no FIFO of that name, or a FIFO nobody holds open.
var ErrNoReader = errors.New("guest FIFO has no reader")

// maxFIFOMessage is PIPE_BUF: a write of at most this much is whole or not at all.
const maxFIFOMessage = 4096

// WriteFIFO writes body, whole, to the FIFO name in d for the process reading it. The guest owns the folder, so the name may
// be anything: a link is not followed, and nothing but a FIFO of the guest's own account is written. It never waits: with no
// reader it is ErrNoReader, and a FIFO too full to take the message is ErrBusy.
func (d *Directory) WriteFIFO(ctx context.Context, name string, body []byte) error {
	if !validName(name) {
		return ErrEscape
	}
	if len(body) == 0 || len(body) > maxFIFOMessage {
		return ErrTooLarge
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("write guest FIFO: %w", err)
	}
	conn, err := d.file.SyscallConn()
	if err != nil {
		return fmt.Errorf("access guest directory descriptor: %w", err)
	}
	fd, openErr := -1, error(nil)
	if ctlErr := conn.Control(func(dir uintptr) {
		fd, openErr = openBeneath(int(dir), name, syscall.O_WRONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW)
	}); ctlErr != nil {
		return fmt.Errorf("access guest directory descriptor: %w", ctlErr)
	}
	if errors.Is(openErr, syscall.ENOENT) || errors.Is(openErr, syscall.ENXIO) {
		return fmt.Errorf("%w: %w", ErrNoReader, openErr)
	}
	if openErr != nil {
		return openErr
	}
	defer func() { _ = syscall.Close(fd) }()
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		return fmt.Errorf("stat guest FIFO: %w", err)
	}
	if st.Mode&unix.S_IFMT != unix.S_IFIFO {
		return ErrNotRegular
	}
	if st.Uid != d.uid {
		return ErrOwner
	}
	switch _, err := syscall.Write(fd, body); {
	case errors.Is(err, syscall.EAGAIN):
		return fmt.Errorf("%w: %w", ErrBusy, err)
	case errors.Is(err, syscall.EPIPE):
		return fmt.Errorf("%w: %w", ErrNoReader, err)
	case err != nil:
		return fmt.Errorf("write guest FIFO: %w", err)
	}
	return nil
}
