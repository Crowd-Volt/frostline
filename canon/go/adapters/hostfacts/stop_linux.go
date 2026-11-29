package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
	"frostline/ports"
)

// StandbyClaim takes the device's standby-claim lock (statelayout.StandbyClaimLock), the lock `up --warm` holds while it
// stages and claims a standby (same session id, a new app), so a stop sees a claim whole: not begun, or done, never
// half-staged. It waits up to within, then answers ports.ErrClaimBusy. The file is opened without following links. A device
// with no state folder has no standby (as frostline_warm_pool._standby_lock): nothing can be claimed there, so nothing is
// waited for, and the folder is not made. release drops the lock.
func StandbyClaim(ctx context.Context, state, device string, within time.Duration) (release func(), err error) {
	if device != "" && !validDevice(device) {
		return nil, fmt.Errorf("the standby claim lock: %q is not a device name", device)
	}
	if info, serr := os.Stat(statelayout.DeviceRoot(state, device)); serr != nil || !info.IsDir() {
		if serr == nil || errors.Is(serr, fs.ErrNotExist) || errors.Is(serr, unix.ENOTDIR) {
			return func() {}, nil
		}
		return nil, fmt.Errorf("the standby claim lock: %w", serr)
	}
	fd, err := unix.Open(statelayout.StandbyClaimLock(state, device), unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("the standby claim lock: %w", err)
	}
	locked := make(chan error)
	abandoned := make(chan struct{})
	go func() { // a blocking flock cannot be cancelled: it is left to finish and let go if nobody waits for it any more
		err := unix.Flock(fd, unix.LOCK_EX)
		select {
		case locked <- err:
		case <-abandoned:
			_ = unix.Close(fd)
		}
	}()
	timer := time.NewTimer(within)
	defer timer.Stop()
	select {
	case err := <-locked:
		if err != nil {
			_ = unix.Close(fd)
			return nil, fmt.Errorf("the standby claim lock: %w", err)
		}
		return func() { _ = unix.Close(fd) }, nil
	case <-timer.C:
		close(abandoned)
		return nil, ports.ErrClaimBusy
	case <-ctx.Done():
		close(abandoned)
		return nil, fmt.Errorf("the standby claim lock: %w", ctx.Err())
	}
}

// validDevice is the shape of a device name the service admits (authz.deviceRE): the name is a path element here, so a
// separator or a dot never gets through.
func validDevice(name string) bool {
	if name == "" || len(name) > 16 {
		return false
	}
	for i := range len(name) {
		c := name[i]
		alnum := c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
		if !alnum && (c != '-' || i == 0) {
			return false
		}
	}
	return true
}

// StandbyClaimer is StandbyClaim of one state folder.
func StandbyClaimer(state string) func(context.Context, string, time.Duration) (func(), error) {
	return func(ctx context.Context, device string, within time.Duration) (func(), error) {
		return StandbyClaim(ctx, state, device, within)
	}
}

// WaitExit returns once the process pid has exited (also when it is not there), after within, or when ctx ends. It
// reports whether the process is gone. It watches a pidfd, so it is woken by the exit and holds no timer of its own beyond the
// bound.
func WaitExit(ctx context.Context, pid int, within time.Duration) (bool, error) {
	fd, err := unix.PidfdOpen(pid, 0)
	if err != nil {
		if errors.Is(err, unix.ESRCH) {
			return true, nil
		}
		return false, fmt.Errorf("pidfd_open: %w", err)
	}
	defer func() { _ = unix.Close(fd) }()
	var wake [2]int
	if err := unix.Pipe2(wake[:], unix.O_CLOEXEC|unix.O_NONBLOCK); err != nil {
		return false, fmt.Errorf("pipe: %w", err)
	}
	stop, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		select {
		case <-ctx.Done():
			_, _ = unix.Write(wake[1], []byte{1})
		case <-stop:
		}
	}()
	defer func() {
		close(stop)
		<-done
		_ = unix.Close(wake[0])
		_ = unix.Close(wake[1])
	}()
	end := time.Now().Add(within)
	for {
		left := time.Until(end)
		if left <= 0 {
			return false, nil
		}
		fds := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}, {Fd: int32(wake[0]), Events: unix.POLLIN}} //nolint:gosec // descriptors fit int32
		n, err := unix.Poll(fds, int(left.Milliseconds())+1)
		if errors.Is(err, unix.EINTR) {
			continue
		}
		if err != nil {
			return false, fmt.Errorf("poll: %w", err)
		}
		switch {
		case n == 0:
			return false, nil
		case fds[0].Revents != 0:
			return true, nil
		default:
			return false, fmt.Errorf("waiting for process %d: %w", pid, ctx.Err())
		}
	}
}
