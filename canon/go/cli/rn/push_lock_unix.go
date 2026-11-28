//go:build unix

package rn

import (
	"os"
	"syscall"
)

// pushLock takes the exclusive advisory lock on f and keeps it until f is closed. It waits as long as another push holds it,
// as the Python's flock did.
func pushLock(f *os.File) error {
	conn, err := f.SyscallConn()
	if err != nil {
		return err
	}
	var lockErr error
	if err := conn.Control(func(fd uintptr) {
		for {
			lockErr = syscall.Flock(int(fd), syscall.LOCK_EX) //nolint:gosec // a file descriptor
			if lockErr != syscall.EINTR {
				return
			}
		}
	}); err != nil {
		return err
	}
	return lockErr
}
