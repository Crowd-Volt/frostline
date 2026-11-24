package wire

import (
	"fmt"
	"net"
	"os"
	"syscall"
	"unsafe"
)

const (
	soPassPidfd = 76   // SO_PASSPIDFD, Linux 6.5
	scmPidfd    = 0x04 // SCM_PIDFD
)

// passSender asks the kernel to attach each frame's sender to the server end: credentials and a pidfd.
func passSender(c *net.UnixConn) error {
	raw, err := c.SyscallConn()
	if err != nil {
		return fmt.Errorf("wire: sender credentials: %w", err)
	}
	var inner error
	if err := raw.Control(func(fd uintptr) {
		if e := syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_PASSCRED, 1); e != nil {
			inner = e
			return
		}
		inner = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, soPassPidfd, 1)
	}); err != nil {
		return fmt.Errorf("wire: sender credentials: %w", err)
	}
	if inner != nil {
		return fmt.Errorf("wire: sender credentials: %w", inner)
	}
	return nil
}

func isCreds(m *syscall.SocketControlMessage) bool { return m.Header.Type == syscall.SCM_CREDENTIALS }

// senderMessage takes an SCM_CREDENTIALS or SCM_PIDFD message into from. It reports whether the message was one of them.
func senderMessage(m *syscall.SocketControlMessage, from *frameSender) (bool, error) {
	switch m.Header.Type {
	case syscall.SCM_CREDENTIALS:
		cr, err := syscall.ParseUnixCredentials(m)
		if err != nil {
			return true, refuse("invalid sender credentials")
		}
		got := Sender{PID: cr.Pid, UID: cr.Uid, GID: cr.Gid}
		switch {
		case cr.Pid <= 0:
			return true, refuse("sender without a pid")
		case from.creds == nil:
			from.creds = &got
		case *from.creds != got:
			return true, refuse("one frame written by two processes")
		}
		return true, nil
	case scmPidfd:
		if len(m.Data) != 4 {
			return true, refuse("invalid sender pidfd")
		}
		fd := int(int32(uint32(m.Data[0]) | uint32(m.Data[1])<<8 | uint32(m.Data[2])<<16 | uint32(m.Data[3])<<24)) //nolint:gosec // a descriptor number
		if fd < 0 {
			return true, refuse("invalid sender pidfd")
		}
		syscall.CloseOnExec(fd)
		f := os.NewFile(uintptr(fd), "sender-pidfd")
		if from.pidfd == nil {
			from.pidfd = f
		} else {
			_ = f.Close()
		}
		return true, nil
	}
	return false, nil
}

// sameProcess reports whether two pidfds name one live process. On pidfs (Linux 6.9 and later, below the kit's 6.11
// floor) every process has its own inode, so equal inodes are the same process; a readable pidfd is an exited one.
func sameProcess(a, b *os.File) bool {
	if a == nil || b == nil {
		return false
	}
	var sa, sb syscall.Stat_t
	if syscall.Fstat(int(a.Fd()), &sa) != nil || syscall.Fstat(int(b.Fd()), &sb) != nil {
		return false
	}
	return sa.Dev == sb.Dev && sa.Ino == sb.Ino && !pidfdExited(int(b.Fd()))
}

func pidfdExited(fd int) bool {
	type pollFd struct {
		fd      int32
		events  int16
		revents int16
	}
	for {
		fds := []pollFd{{fd: int32(fd), events: 1}} //nolint:gosec // a descriptor number
		ts := syscall.Timespec{}
		n, _, e := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&fds[0])), 1, //nolint:gosec // ppoll on one pidfd
			uintptr(unsafe.Pointer(&ts)), 0, 0, 0) //nolint:gosec // a zero timeout
		if e == syscall.EINTR {
			continue
		}
		return e != 0 || n > 0
	}
}
