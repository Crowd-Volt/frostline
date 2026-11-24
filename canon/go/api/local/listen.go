package local

import (
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"syscall"
)

// SystemdListener returns the one stream socket systemd passed (LISTEN_PID, LISTEN_FDS=1, fd 3), as
// frostline-core.socket does. The listening fd stays with systemd across service restarts, so callers queue in its backlog
// instead of being refused while the service is down.
func SystemdListener() (*net.UnixListener, error) {
	if os.Getenv("LISTEN_PID") != strconv.Itoa(os.Getpid()) {
		return nil, errors.New("no socket passed by systemd (LISTEN_PID does not name this process)")
	}
	if os.Getenv("LISTEN_FDS") != "1" {
		return nil, fmt.Errorf("want exactly one socket from systemd, got LISTEN_FDS=%q", os.Getenv("LISTEN_FDS"))
	}
	for _, k := range []string{"LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"} {
		_ = os.Unsetenv(k) // not inherited by what the service starts
	}
	syscall.CloseOnExec(3)
	f := os.NewFile(3, "frostline-core.socket")
	defer func() { _ = f.Close() }() // FileListener holds its own descriptor
	l, err := net.FileListener(f)
	if err != nil {
		return nil, err
	}
	ul, ok := l.(*net.UnixListener)
	if !ok {
		_ = l.Close()
		return nil, errors.New("systemd socket is not a unix stream socket")
	}
	if perr := passSender(ul); perr != nil {
		_ = ul.Close()
		return nil, perr
	}
	// The socket's directory chain is root's and writable by nobody else, and the socket inode is root's: no other
	// account can replace, redirect or re-mode the endpoint the core serves.
	path := ul.Addr().String()
	dir, err := TrustedDir(filepath.Dir(path))
	if err != nil {
		_ = ul.Close()
		return nil, fmt.Errorf("socket directory: %w", err)
	}
	defer func() { _ = syscall.Close(dir) }()
	var st syscall.Stat_t
	sfd, err := syscall.Openat(dir, filepath.Base(path), oPathFlag|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err == nil {
		err = syscall.Fstat(sfd, &st)
		_ = syscall.Close(sfd)
	}
	if err != nil || st.Mode&syscall.S_IFMT != syscall.S_IFSOCK || st.Uid != 0 {
		_ = ul.Close()
		return nil, errors.New("the core socket must be a root-owned socket (frostline-core.socket: SocketUser=root)")
	}
	return ul, nil
}

// PassSenders prepares a listener the caller bound itself (tests and test binaries; the service takes its socket from
// systemd only, SystemdListener). It turns on SO_PASSCRED and SO_PASSPIDFD, as SystemdListener does.
func PassSenders(l *net.UnixListener) error { return passSender(l) }

// passSender turns on SO_PASSCRED and SO_PASSPIDFD on the listener, before any peer connects: every accepted connection
// inherits them, so the kernel attaches the sender to every byte a client writes, even bytes written before accept.
func passSender(l *net.UnixListener) error {
	raw, err := l.SyscallConn()
	if err != nil {
		return fmt.Errorf("listener: %w", err)
	}
	var inner error
	if err := raw.Control(func(fd uintptr) {
		if e := syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_PASSCRED, 1); e != nil {
			inner = e
			return
		}
		inner = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, soPassPidfd, 1)
	}); err != nil {
		return fmt.Errorf("listener: %w", err)
	}
	if inner != nil {
		return fmt.Errorf("listener: sender credentials: %w", inner)
	}
	return nil
}

const soPassPidfd = 76 // SO_PASSPIDFD, Linux 6.5
