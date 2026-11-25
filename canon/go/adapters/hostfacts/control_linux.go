package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
)

const (
	controlPathFlag  = 0x200000
	controlPeerPIDFD = 77
)

// SupervisorPID is the process identity in a host-issued session record.
type SupervisorPID int32

// ControlEndpoint identifies an endpoint using only host-owned session data.
type ControlEndpoint struct {
	Root string
	Key  ctrl.SessionKey
	UID  uint32
	PID  SupervisorPID
}

// ErrControlPeer means the endpoint or its peer did not match the host record.
var ErrControlPeer = errors.New("untrusted device control endpoint")

// Dial pins and authenticates the resident worker's host control socket.
func (e ControlEndpoint) Dial(ctx context.Context) (net.Conn, error) {
	if e.PID <= 0 || e.Key == "" || !filepath.IsAbs(e.Root) || filepath.Clean(e.Root) != e.Root || e.Root == "/" {
		return nil, ErrControlPeer
	}
	folder, err := openControlDirectory(ctx, model.NewHostPath(e.Root+"/control-socket"))
	if err != nil {
		return nil, err
	}
	defer syscall.Close(folder) //nolint:errcheck // release directory
	var info syscall.Stat_t
	if statErr := syscall.Fstat(folder, &info); statErr != nil {
		return nil, fmt.Errorf("inspect control directory: %w", statErr)
	}
	if info.Uid != e.UID || info.Mode&0o7777 != 0o700 {
		return nil, ErrControlPeer
	}
	hash := sha256.Sum256([]byte(e.Key))
	name := fmt.Sprintf("%x.sock", hash[:12])
	fd, err := syscall.Openat(folder, name, controlPathFlag|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("pin control socket: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release inode
	if statErr := syscall.Fstat(fd, &info); statErr != nil {
		return nil, fmt.Errorf("inspect control socket: %w", statErr)
	}
	if info.Uid != e.UID || info.Mode != syscall.S_IFSOCK|0o600 {
		return nil, ErrControlPeer
	}
	dialer := net.Dialer{}
	conn, err := dialer.DialContext(ctx, "unix", fmt.Sprintf("/proc/self/fd/%d", fd))
	if err != nil {
		return nil, fmt.Errorf("connect control socket: %w", err)
	}
	if err = e.verifyPeer(conn); err != nil {
		_ = conn.Close()
		return nil, err
	}
	return conn, nil
}

func openControlDirectory(ctx context.Context, root model.HostPath) (int, error) {
	absolute := root.Path()
	if !strings.HasPrefix(absolute, "/") || absolute == "/" {
		return -1, fmt.Errorf("pin control directory: %w", errOutsideState)
	}
	flags := controlPathFlag | syscall.O_DIRECTORY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	fd, err := syscall.Open("/", flags, 0)
	if err != nil {
		return -1, fmt.Errorf("open control root: %w", err)
	}
	for part := range strings.SplitSeq(absolute[1:], "/") {
		if ctxErr := ctx.Err(); ctxErr != nil {
			_ = syscall.Close(fd)
			return -1, fmt.Errorf("pin control directory: %w", ctxErr)
		}
		next, openErr := syscall.Openat(fd, part, flags, 0)
		_ = syscall.Close(fd)
		if openErr != nil {
			return -1, fmt.Errorf("pin control directory: %w", openErr)
		}
		fd = next
	}
	return fd, nil
}

func (e ControlEndpoint) verifyPeer(conn net.Conn) error {
	unix, ok := conn.(*net.UnixConn)
	if !ok {
		return ErrControlPeer
	}
	raw, err := unix.SyscallConn()
	if err != nil {
		return fmt.Errorf("access control descriptor: %w", err)
	}
	peerFD := -1
	var peerErr error
	if controlErr := raw.Control(func(fd uintptr) {
		credentials, credErr := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		if credErr != nil || credentials == nil || credentials.Uid != e.UID || credentials.Pid != int32(e.PID) {
			peerErr = ErrControlPeer
			return
		}
		peerFD, peerErr = syscall.GetsockoptInt(int(fd), syscall.SOL_SOCKET, controlPeerPIDFD)
	}); controlErr != nil {
		return fmt.Errorf("inspect control descriptor: %w", controlErr)
	}
	if peerErr != nil || peerFD < 0 {
		return ErrControlPeer
	}
	defer syscall.Close(peerFD) //nolint:errcheck // stop tracking the peer
	if !nativeSupervisor(e.PID) || !controlPeerLive(peerFD) {
		return ErrControlPeer
	}
	return nil
}

func nativeSupervisor(pid SupervisorPID) bool {
	file, err := os.Open(fmt.Sprintf("/proc/%d/status", pid)) //nolint:gosec // pid comes from kernel credentials
	if err != nil {
		return false
	}
	defer file.Close() //nolint:errcheck // read-only status
	data, err := io.ReadAll(io.LimitReader(file, 64<<10))
	if err != nil || !bytes.HasSuffix(data, []byte("\n")) {
		return false
	}
	for line := range bytes.SplitSeq(data, []byte("\n")) {
		if rest, ok := bytes.CutPrefix(line, []byte("NoNewPrivs:")); ok {
			return bytes.Equal(bytes.TrimSpace(rest), []byte("0"))
		}
	}
	return false
}

func controlPeerLive(fd int) bool {
	type pollFD struct {
		fd       int32
		events   int16
		returned int16
	}
	for {
		poll := pollFD{fd: int32(fd), events: 1} //nolint:gosec // pidfd from getsockopt
		timeout := syscall.Timespec{}
		n, _, errno := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&poll)), 1, //nolint:gosec // Linux pollfd ABI
			uintptr(unsafe.Pointer(&timeout)), 0, 0, 0) //nolint:gosec // poll one pidfd
		if errno != syscall.EINTR {
			return errno == 0 && n == 0
		}
	}
}
