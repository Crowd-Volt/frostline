package events

import (
	"golang.org/x/sys/unix"
)

// A process's pidfs inode names that one task for as long as the system runs: the kernel never gives it to another process
// before the next boot, and an execve keeps it (Linux 6.9+, where a pidfd lives on pidfs). A pid alone can be reused, and
// reading /proc to tell two holders apart fails on a box whose /proc hides the process (hidepid=invisible hides a non-dumpable
// process even from its own account, #2134); pidfd_open and fstat need no /proc and no permission.

// Inode is the pidfs inode of process pid, or ok false when the process is not there or the kernel's pidfds are anonymous inodes
// (before Linux 6.9 every pidfd shares one inode: nothing to tell two processes apart by).
func Inode(pid int) (ino uint64, ok bool) {
	if pid <= 0 {
		return 0, false
	}
	fd, err := unix.PidfdOpen(pid, 0)
	if err != nil {
		return 0, false
	}
	defer func() { _ = unix.Close(fd) }()
	return inode(fd)
}

func inode(fd int) (uint64, bool) {
	var fs unix.Statfs_t
	if unix.Fstatfs(fd, &fs) != nil || fs.Type != unix.PID_FS_MAGIC {
		return 0, false
	}
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil {
		return 0, false
	}
	return st.Ino, true
}

// pollFds is unix.Poll (a test makes it fail).
var pollFds = unix.Poll

// Runs reports whether process pid is the task whose pidfs inode is ino and has not exited (a zombie has: its pidfd polls
// readable). A record written before the inode was (ino 0) never runs. A signal during the poll (EINTR: the core has many
// children) asks again; any other poll error answers "runs", since only a readable pidfd proves the task exited.
func Runs(pid int, ino uint64) bool {
	if pid <= 0 || ino == 0 {
		return false
	}
	fd, err := unix.PidfdOpen(pid, 0)
	if err != nil {
		return false
	}
	defer func() { _ = unix.Close(fd) }()
	if got, ok := inode(fd); !ok || got != ino {
		return false
	}
	set := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}} //nolint:gosec // a descriptor number fits an int32
	for {
		n, err := pollFds(set, 0)
		if err == unix.EINTR { //nolint:errorlint // unix.Poll returns a bare Errno
			continue
		}
		return err != nil || n == 0
	}
}
