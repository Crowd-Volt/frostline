package local

import (
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

// Stored is a descriptor systemd handed back from the unit's fd store, with its FDNAME.
type Stored = struct {
	Name string
	FD   int
}

// SystemdListener returns the one stream socket systemd passed (LISTEN_PID, LISTEN_FDS, from fd 3), as the user unit
// frostline-core.socket does, and the descriptors systemd handed back from the unit's fd store (the core's control
// channels, named sv-PID-INO: ctrlchan). The listening fd stays with systemd across service restarts, so callers queue in
// its backlog instead of being refused while the service is down. Every descriptor is close-on-exec.
//
// The socket inode must belong to the core's own account and be private to it, and every directory on its way must belong to
// that account or to root and be writable by nobody else: no other account can replace, redirect or re-mode the endpoint.
func SystemdListener() (*net.UnixListener, []Stored, error) {
	if os.Getenv("LISTEN_PID") != strconv.Itoa(os.Getpid()) {
		return nil, nil, errors.New("no socket passed by systemd (LISTEN_PID does not name this process)")
	}
	count, err := strconv.Atoi(os.Getenv("LISTEN_FDS"))
	if err != nil || count < 1 || count > maxPassed {
		return nil, nil, fmt.Errorf("want one socket from systemd and its stored channels, got LISTEN_FDS=%q", os.Getenv("LISTEN_FDS"))
	}
	names := strings.Split(os.Getenv("LISTEN_FDNAMES"), ":")
	for _, k := range []string{"LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"} {
		_ = os.Unsetenv(k) // not inherited by what the service starts
	}
	socket := -1
	var stored []Stored
	for i := range count {
		fd := 3 + i
		syscall.CloseOnExec(fd)
		name := ""
		if i < len(names) {
			name = names[i]
		}
		switch {
		case strings.HasPrefix(name, "sv-"):
			stored = append(stored, Stored{Name: name, FD: fd})
		case socket < 0:
			socket = fd
		default:
			_ = syscall.Close(fd) // a second socket: not ours to serve
		}
	}
	l, err := listenerOn(socket)
	if err != nil {
		for _, s := range stored {
			_ = syscall.Close(s.FD)
		}
		return nil, nil, err
	}
	return l, stored, nil
}

// CloseStored closes descriptors from a unit's fd store that the caller does not keep.
func CloseStored(stored []Stored) {
	for _, s := range stored {
		_ = syscall.Close(s.FD)
	}
}

// maxPassed bounds LISTEN_FDS: the socket and the unit's FileDescriptorStoreMax.
const maxPassed = 1 + 248

func listenerOn(fd int) (*net.UnixListener, error) {
	if fd < 0 {
		return nil, errors.New("systemd passed no socket")
	}
	f := os.NewFile(uintptr(fd), "frostline-core.socket")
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
	if err := CheckSocketPath(ul.Addr().String(), uint32(os.Getuid())); err != nil { //nolint:gosec // a uid
		_ = ul.Close()
		return nil, err
	}
	return ul, nil
}

// CheckSocketPath requires the socket at path to be uid's, private to it (no group or other permission bits), and every
// directory on the way to be uid's or root's and writable by nobody else.
func CheckSocketPath(path string, uid uint32) error {
	dir, err := TrustedDir(filepath.Dir(path), uid)
	if err != nil {
		return fmt.Errorf("socket directory: %w", err)
	}
	defer func() { _ = syscall.Close(dir) }()
	var st syscall.Stat_t
	sfd, err := syscall.Openat(dir, filepath.Base(path), oPathFlag|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err == nil {
		err = syscall.Fstat(sfd, &st)
		_ = syscall.Close(sfd)
	}
	if err != nil || st.Mode&syscall.S_IFMT != syscall.S_IFSOCK || st.Uid != uid || st.Mode&0o077 != 0 {
		return errors.New("the core socket must belong to the account that runs the core and be private to it (frostline-core.socket: SocketMode=0600)")
	}
	return nil
}

const oPathFlag = 0x200000 // O_PATH on linux/arm64 and linux/amd64

// overflowUID is how root's and every other account's files look from inside a user namespace.
const overflowUID = 65534

// UserNamespaceRecord is the file the user-namespace launcher writes inside the holder's namespace, and nowhere else.
const UserNamespaceRecord = "/etc/frostline/userns.json"

// TrustedDir opens an absolute directory without following links and requires every directory on the way, the target
// included, to be uid's or root's and writable by nobody else: no other account can rename, replace or redirect what is in it.
//
// Inside the launcher's user namespace (UserNamespaceRecord exists) root's folders (/, /run, /run/user) show as the overflow
// uid, and so does every other account's: they are accepted as the ancestors of the target when they are not writable by
// others (the launcher checked the kit and the store before it entered, and nothing more can be asserted from inside). The
// target itself keeps the exact check: its owner is uid.
func TrustedDir(dir string, uid uint32) (int, error) {
	_, recordErr := os.Stat(UserNamespaceRecord)
	return trustedDir(dir, uid, recordErr == nil)
}

func trustedDir(dir string, uid uint32, inNamespace bool) (int, error) {
	if !filepath.IsAbs(dir) || filepath.Clean(dir) != dir {
		return -1, errors.New("expected an absolute directory")
	}
	fd, err := syscall.Open("/", oPathFlag|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("trusted directory: %w", err)
	}
	check := func(fd int, at string, target bool) error {
		var st syscall.Stat_t
		if err := syscall.Fstat(fd, &st); err != nil {
			return fmt.Errorf("trusted directory %s: %w", at, err)
		}
		owner := st.Uid == 0 || st.Uid == uid || (inNamespace && !target && st.Uid == overflowUID)
		if !owner || st.Mode&0o022 != 0 {
			return fmt.Errorf("%s must belong to uid %d or root and be writable by no other account", at, uid)
		}
		return nil
	}
	parts := strings.FieldsFunc(dir, func(r rune) bool { return r == '/' })
	if err := check(fd, "/", len(parts) == 0); err != nil {
		_ = syscall.Close(fd)
		return -1, err
	}
	at := ""
	for i, part := range parts {
		at += "/" + part
		next, err := syscall.Openat(fd, part, oPathFlag|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(fd)
		if err != nil {
			return -1, fmt.Errorf("trusted directory %s: %w", at, err)
		}
		fd = next
		if err := check(fd, at, i == len(parts)-1); err != nil {
			_ = syscall.Close(fd)
			return -1, err
		}
	}
	return fd, nil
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
