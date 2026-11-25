package hostfacts

import (
	"fmt"
	"io"
	"net"
	"os"
	"syscall"

	"frostline/adapters/ctrl"
)

const (
	controlGetSeals      = 1034
	controlRequiredSeals = 0x0f
	maxControlAttachment = 64 << 20
)

// ReceiveControlAttachment reads the first frame byte and checks its sealed
// capture descriptor. The connection must have passed ControlEndpoint.Dial.
func ReceiveControlAttachment(conn net.Conn, first []byte) (io.ReadCloser, error) {
	unix, ok := conn.(*net.UnixConn)
	if !ok || len(first) != 1 {
		return nil, ErrControlPeer
	}
	oob := make([]byte, syscall.CmsgSpace(8))
	n, control, flags, _, err := unix.ReadMsgUnix(first, oob)
	if err != nil {
		return nil, fmt.Errorf("receive control attachment: %w", err)
	}
	fds, err := captureFDs(oob[:control])
	if err != nil || len(fds) > 1 || !completeAttachmentByte(n, flags) {
		for _, fd := range fds {
			_ = syscall.Close(fd)
		}
		return nil, ErrControlPeer
	}
	if len(fds) == 0 {
		return nil, ctrl.ErrNoAttachment // the resident sends an error frame without a descriptor
	}
	fd := fds[0]
	file, err := checkedCaptureFile(fd)
	if err != nil {
		_ = syscall.Close(fd)
		return nil, err
	}
	return file, nil
}

func completeAttachmentByte(n, flags int) bool {
	return n == 1 && flags&(syscall.MSG_TRUNC|syscall.MSG_CTRUNC) == 0
}

func captureFDs(raw []byte) ([]int, error) {
	messages, err := syscall.ParseSocketControlMessage(raw)
	if err != nil {
		return nil, fmt.Errorf("parse control attachment: %w", err)
	}
	var fds []int
	var invalid bool
	for _, message := range messages {
		if message.Header.Level != syscall.SOL_SOCKET || message.Header.Type != syscall.SCM_RIGHTS {
			invalid = true
			continue
		}
		rights, parseErr := syscall.ParseUnixRights(&message)
		if parseErr != nil {
			invalid = true
		}
		fds = append(fds, rights...)
	}
	if invalid {
		return fds, ErrControlPeer
	}
	return fds, nil
}

func checkedCaptureFile(fd int) (io.ReadCloser, error) {
	seals, _, errno := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), controlGetSeals, 0)
	if errno != 0 || seals&controlRequiredSeals != controlRequiredSeals {
		return nil, ErrControlPeer
	}
	var info syscall.Stat_t
	if err := syscall.Fstat(fd, &info); err != nil {
		return nil, fmt.Errorf("inspect capture attachment: %w", err)
	}
	if info.Mode&syscall.S_IFMT != syscall.S_IFREG || info.Size < 1 || info.Size > maxControlAttachment {
		return nil, ErrControlPeer
	}
	file := os.NewFile(uintptr(fd), "resident-capture")
	return &captureReader{SectionReader: io.NewSectionReader(file, 0, info.Size), file: file}, nil
}

type captureReader struct {
	*io.SectionReader
	file *os.File
}

func (r *captureReader) Close() error {
	if err := r.file.Close(); err != nil {
		return fmt.Errorf("close capture attachment: %w", err)
	}
	return nil
}
