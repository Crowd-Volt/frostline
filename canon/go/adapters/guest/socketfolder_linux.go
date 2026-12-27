package guest

import (
	"errors"
	"fmt"
	"net"
	"os"

	"golang.org/x/sys/unix"
)

const socketDir = unix.O_RDONLY | unix.O_DIRECTORY | unix.O_CLOEXEC | unix.O_NOFOLLOW

var (
	// ErrSocketFolder is a folder or a socket that is not the device's own: a link, another account's, another file system's.
	ErrSocketFolder = errors.New("the device's DNS folder is not a plain folder of this device")
	// ErrNoDaemon is a daemon of the device that does not answer at its socket.
	ErrNoDaemon = errors.New("the device's DNS daemon is not answering")
)

// SocketFolder opens the folder of a device's own daemons, DEVICE/var/run, one component at a time without following a link but the runtime's own (var -> private/var): code in
// the device can write its prefix. Every component must be this account's, on the prefix's own file system.
func SocketFolder(device string) (*os.File, uint64, error) {
	cur, err := unix.Open(device, socketDir, 0)
	if err != nil {
		return nil, 0, fmt.Errorf("%w: %w", ErrSocketFolder, err)
	}
	var top unix.Stat_t
	if err = unix.Fstat(cur, &top); err != nil || int(top.Uid) != os.Geteuid() {
		_ = unix.Close(cur)
		return nil, 0, ErrSocketFolder
	}
	todo, linked := []string{"var", "run"}, false
	for len(todo) > 0 {
		next, err := unix.Openat(cur, todo[0], socketDir, 0)
		if err != nil {
			target := make([]byte, 64)
			n, _ := unix.Readlinkat(cur, todo[0], target)
			if todo[0] == "var" && !linked && n > 0 && string(target[:n]) == "private/var" {
				todo, linked = append([]string{"private"}, todo...), true
				continue
			}
			_ = unix.Close(cur)
			return nil, 0, fmt.Errorf("%w: %w", ErrSocketFolder, err)
		}
		_ = unix.Close(cur)
		cur, todo = next, todo[1:]
		var st unix.Stat_t
		if err = unix.Fstat(cur, &st); err != nil || st.Dev != top.Dev || st.Uid != top.Uid {
			_ = unix.Close(cur)
			return nil, 0, ErrSocketFolder
		}
	}
	return os.NewFile(uintptr(cur), "run"), top.Dev, nil //nolint:gosec // a descriptor
}

// SetMark lays the empty file NAME into folder, whose being there is all that the device's programs read of it, or takes it away. No link is followed.
func SetMark(folder *os.File, name string, lay bool) error {
	if !lay {
		if err := unix.Unlinkat(int(folder.Fd()), name, 0); err != nil && !errors.Is(err, unix.ENOENT) {
			return fmt.Errorf("take the device's mark %s away: %w", name, err)
		}
		return nil
	}
	fd, err := unix.Openat(int(folder.Fd()), name, unix.O_CREAT|unix.O_WRONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("lay the mark %s into the device: %w", name, err)
	}
	return unix.Close(fd) //nolint:wrapcheck // nothing was written
}

// SocketAt is the inode of the socket NAME in folder (0: no socket of this device there).
func SocketAt(folder *os.File, dev uint64, name string) uint64 {
	var st unix.Stat_t
	if unix.Fstatat(int(folder.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil || st.Mode&unix.S_IFMT != unix.S_IFSOCK || st.Dev != dev {
		return 0
	}
	return st.Ino
}

// SocketPath names NAME in folder, short whatever the device folder's length (a socket's address holds 108 bytes).
func SocketPath(folder *os.File, name string) string {
	return fmt.Sprintf("/proc/self/fd/%d/%s", folder.Fd(), name)
}

// DialSocket connects to the socket NAME in folder, opened without following a link and checked to be a socket of the device.
func DialSocket(folder *os.File, dev uint64, name string) (*net.UnixConn, error) {
	fd, err := unix.Openat(int(folder.Fd()), name, unix.O_PATH|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrNoDaemon, err)
	}
	defer func() { _ = unix.Close(fd) }()
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFSOCK || st.Dev != dev {
		return nil, ErrSocketFolder
	}
	conn, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: fmt.Sprintf("/proc/self/fd/%d", fd), Net: "unix"})
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrNoDaemon, err)
	}
	return conn, nil
}
