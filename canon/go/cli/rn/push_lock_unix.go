//go:build unix

package rn

import (
	"os"
	"syscall"
)

// lockFile takes the exclusive advisory lock on f and keeps it until f is closed. It waits as long as another push holds it.
func lockFile(f *os.File) error {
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
