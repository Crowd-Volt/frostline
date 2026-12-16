//go:build linux

package run

import (
	"runtime"
	"sync"

	"golang.org/x/sys/unix"
)

// spawner forks every worker from one OS thread that lives as long as this process and has a filesystem context of its own
// (unshare CLONE_FS) whose umask is 077. `frostline mcp` starts workers from many goroutines while others write
// files:
//   - Pdeathsig (Go's SysProcAttr, and setpriv --pdeathsig in the chain) follows the thread that forked the worker, not the
//     process: a warm worker forked on a pool thread that a goroutine later ends locked would be killed with that thread.
//   - The umask is the process's: set around a start on a shared thread, a concurrent call's files took 077 and a concurrent
//     start could restore 022 before its own fork.
//
// A kernel or filter that refuses the unshare leaves the old way, the umask set around each start, but on this one thread, so
// starts no longer race each other.
type spawner struct {
	jobs chan func(ownFS bool)
	once sync.Once
}

var workerSpawner spawner //nolint:gochecknoglobals // the one thread workers are forked from, for the process's life

// spawn runs start, which forks a child, on the spawner's thread with umask 077.
func (s *spawner) spawn(start func() error) error {
	s.once.Do(func() {
		s.jobs = make(chan func(ownFS bool))
		go func() {
			runtime.LockOSThread() // never unlocked: the thread ends only with the process
			ownFS := unix.Unshare(unix.CLONE_FS) == nil
			if ownFS {
				unix.Umask(0o077)
			}
			for job := range s.jobs {
				job(ownFS)
			}
		}()
	})
	done := make(chan error, 1)
	s.jobs <- func(ownFS bool) {
		if ownFS {
			done <- start()
			return
		}
		old := unix.Umask(0o077)
		err := start()
		unix.Umask(old)
		done <- err
	}
	return <-done
}
