package guest

import (
	"os"
	"strings"
	"syscall"

	"frostline/domain/model"
)

// tmpfsMagic is the statfs type of a tmpfs (linux/magic.h TMPFS_MAGIC).
const tmpfsMagic = 0x01021994

// OpenLiveHome pins a running device's live app home for a fork's copy: prefix/Users/runner beneath root, the root of one of the
// device's own (non-device) processes that the host opened from /proc/PID/root. prefix is the device's prefix as its host-owned
// session record names it. The lookup stays beneath root and follows no link, so the device's own files cannot point it anywhere
// else (an absolute link would otherwise resolve against the core's root); it may cross the device's own mounts, since the home is
// a tmpfs mounted in the device's namespace. The folder must be the account's, on a tmpfs. The caller closes the O_PATH descriptor
// it answers, and the copy reads through it (/proc/self/fd/N/.), so it reads that very folder.
func OpenLiveHome(root *os.File, prefix model.GuestPath, uid uint32) (*os.File, error) {
	path := prefix.UnsafeGuestPath()
	if !strings.HasPrefix(path, "/") {
		return nil, ErrEscape
	}
	relative := strings.TrimPrefix(path, "/") + "/Users/runner"
	for part := range strings.SplitSeq(relative, "/") {
		if !validName(part) {
			return nil, ErrEscape
		}
	}
	name, err := syscall.BytePtrFromString(relative)
	if err != nil {
		return nil, ErrEscape
	}
	conn, err := root.SyscallConn()
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller's own descriptor
	}
	fd, openErr := -1, error(nil)
	if err := conn.Control(func(dir uintptr) {
		fd, openErr = openat2(int(dir), name, openHow{flags: oPath | syscall.O_DIRECTORY | syscall.O_CLOEXEC, resolve: resolveBeneathNoLnk}) //nolint:gosec // a descriptor
	}); err != nil {
		return nil, err //nolint:wrapcheck // the caller's own descriptor
	}
	if openErr != nil {
		return nil, openErr
	}
	var st syscall.Stat_t
	var fs syscall.Statfs_t
	if syscall.Fstat(fd, &st) != nil || st.Uid != uid {
		_ = syscall.Close(fd)
		return nil, ErrOwner
	}
	if syscall.Fstatfs(fd, &fs) != nil || fs.Type != tmpfsMagic {
		_ = syscall.Close(fd)
		return nil, ErrEscape
	}
	return os.NewFile(uintptr(fd), "live home"), nil
}
