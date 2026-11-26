package serve

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

// ErrRunning reports a second serve of one account.
var ErrRunning = errors.New("serve: another frostline serve of this account is already running")

const lockFile = "serve.lock"

// lockState takes the account's exclusive serve lock for the life of the process (REVIEW-1684 finding 4). Two serves on
// one State directory would replay and compact the same upload journal, losing each other's owner lines, and would each
// allow the member's full request cap. The kernel drops the lock when the process dies, so no stale lock exists. The
// file holds the holder's pid for the message only. The returned func releases the lock.
func lockState(state string) (func(), error) {
	path := filepath.Join(state, lockFile)
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600) // #nosec G304 -- the member's own private state directory
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 {
		_ = f.Close()
		return nil, fmt.Errorf("serve: %s must be a regular file private to this account", path)
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil { //nolint:gosec // G115: a descriptor fits in an int
		holder := "unknown"
		if b, rerr := os.ReadFile(path); rerr == nil { //nolint:gosec // G304: the lock file named above
			if pid := strings.TrimSpace(string(b)); pid != "" {
				holder = pid
			}
		}
		_ = f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, fmt.Errorf("%w (pid %s): stop it first, or manage the one the unit runs with systemctl", ErrRunning, holder)
		}
		return nil, fmt.Errorf("serve: lock %s: %w", path, err)
	}
	_ = f.Truncate(0)
	_, _ = f.WriteAt([]byte(strconv.Itoa(os.Getpid())+"\n"), 0)
	return func() { _ = f.Close() }, nil
}
