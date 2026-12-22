package callerio

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"syscall"
	"time"
)

var errRecordingPipe = errors.New("recording artifact requires a read-only pipe")

func writeRecording(ctx context.Context, path string, source *os.File, size int64, disk func(*os.File, bool) error) error {
	if size < 0 || size > MaxTreeBytes {
		return errArtifactSize
	}
	reader, err := recordingReader(source)
	if err != nil {
		return err
	}
	defer func() { _ = reader.Close() }()
	stop := context.AfterFunc(ctx, func() { _ = reader.Close() })
	defer stop()

	spool, err := os.CreateTemp("", "frostline-record-*.tar")
	if err != nil {
		return fmt.Errorf("create recording archive stage: %w", err)
	}
	defer func() { _ = spool.Close() }()
	if unlinkErr := os.Remove(spool.Name()); unlinkErr != nil {
		return fmt.Errorf("unlink recording archive stage: %w", unlinkErr)
	}

	_, copyErr := io.CopyN(spool, reader, size)
	if cause := context.Cause(ctx); cause != nil {
		return cause
	}
	if copyErr != nil {
		return fmt.Errorf("copy recording archive: %w", errors.Join(errArtifactSize, copyErr))
	}
	var extra [1]byte
	count, endErr := reader.Read(extra[:])
	if cause := context.Cause(ctx); cause != nil {
		return cause
	}
	if count != 0 || !errors.Is(endErr, io.EOF) {
		return fmt.Errorf("finish recording archive: %w", errors.Join(errArtifactSize, endErr))
	}
	return writeDir(ctx, path, spool, size, false, disk)
}

// SCM_RIGHTS readers may arrive as blocking descriptors. Register a
// nonblocking duplicate with Go's poller so cancellation interrupts reads.
func recordingReader(source *os.File) (*os.File, error) {
	info, err := source.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat recording pipe: %w", err)
	}
	if info.Mode()&os.ModeNamedPipe == 0 {
		return nil, errRecordingPipe
	}
	raw, err := source.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("access recording pipe: %w", err)
	}
	var duplicate uintptr
	var statusErr error
	controlErr := raw.Control(func(fd uintptr) {
		flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, fd, syscall.F_GETFL, 0)
		if errno != 0 {
			statusErr = errno
			return
		}
		if flags&syscall.O_ACCMODE != syscall.O_RDONLY {
			statusErr = errRecordingPipe
			return
		}
		duplicate, _, errno = syscall.Syscall(syscall.SYS_FCNTL, fd, syscall.F_DUPFD_CLOEXEC, 0)
		if errno != 0 {
			statusErr = errno
		}
	})
	if err := errors.Join(controlErr, statusErr); err != nil {
		return nil, fmt.Errorf("duplicate recording pipe: %w", err)
	}
	if err := syscall.SetNonblock(int(duplicate), true); err != nil {
		_ = syscall.Close(int(duplicate))
		return nil, fmt.Errorf("set recording pipe nonblocking: %w", err)
	}
	reader := os.NewFile(duplicate, "recording artifact pipe")
	if reader == nil {
		_ = syscall.Close(int(duplicate))
		return nil, errRecordingPipe
	}
	if err := reader.SetReadDeadline(time.Time{}); err != nil {
		_ = reader.Close()
		return nil, fmt.Errorf("register recording pipe: %w", err)
	}
	return reader, nil
}
