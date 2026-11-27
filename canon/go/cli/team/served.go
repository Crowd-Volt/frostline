package team

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// A member's served calls run as the service user, in the member's own slice of that user's systemd manager
// (stack/tools/frostline_served.py): an `up` in flight, and the supervisor, runner and resident worker each device leaves
// behind. They are not the member's processes and not in the member's units, so neither EndProcesses nor stopping a unit
// ends them.

const (
	// servedWait is how long the processes of a killed slice have to be gone: SIGKILL ends them at once unless one is stuck
	// in the kernel.
	servedWait = 10 * time.Second
	servedPoll = 50 * time.Millisecond
)

// servedSlice is the cgroup of member's served slice.
func (b *Box) servedSlice(member uint32) (string, error) {
	name, err := os.ReadFile(filepath.Join(b.Etc, "user"))
	if err != nil {
		return "", fmt.Errorf("%w: cannot tell which account is Frostline's service user: %w", ErrTeam, err)
	}
	service, err := b.Lookup(strings.TrimSpace(string(name)))
	if err != nil {
		return "", fmt.Errorf("%w: look up Frostline's service user: %w", ErrTeam, err)
	}
	root := b.CgroupRoot
	if root == "" {
		root = "/sys/fs/cgroup"
	}
	return filepath.Join(root, "user.slice", fmt.Sprintf("user-%d.slice", service.UID), fmt.Sprintf("user@%d.service", service.UID),
		"frostline.slice", "frostline-served.slice", fmt.Sprintf("frostline-served-%d.slice", member)), nil
}

// gone reports whether err, from a file of the cgroup at dir, only says that the cgroup is not there (any more).
func gone(dir string, err error) bool {
	if errors.Is(err, syscall.ENODEV) { // removed between the open and the read or write
		return true
	}
	if !errors.Is(err, fs.ErrNotExist) {
		return false
	}
	_, serr := os.Lstat(dir)
	return errors.Is(serr, fs.ErrNotExist)
}

// killCgroup sends SIGKILL to every process in the cgroup at dir and below it. The kernel does it in one step
// (cgroup.kill), so a process cannot get away by ignoring SIGTERM, by detaching or by forking meanwhile. A cgroup that is
// not there has nothing to kill.
func killCgroup(dir string) error {
	f, err := os.OpenFile(filepath.Join(dir, "cgroup.kill"), os.O_WRONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- a cgroup file under a fixed path
	if err == nil {
		_, err = f.WriteString("1")
		err = errors.Join(err, f.Close())
	}
	if err != nil && !gone(dir, err) {
		return fmt.Errorf("kill %s: %w", filepath.Base(dir), err)
	}
	return nil
}

// populated reports whether a process is left in the cgroup at dir or below it.
func populated(dir string) (bool, error) {
	events, err := os.ReadFile(filepath.Join(dir, "cgroup.events")) // #nosec G304 -- a cgroup file under a fixed path
	if gone(dir, err) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("read the state of %s: %w", filepath.Base(dir), err)
	}
	for line := range strings.Lines(string(events)) {
		switch strings.TrimSpace(line) {
		case "populated 0":
			return false, nil
		case "populated 1":
			return true, nil
		}
	}
	return false, fmt.Errorf("read the state of %s: cgroup.events does not say whether it is populated", filepath.Base(dir))
}

// emptied waits, at most b.ServedWait, until no process is left in the cgroup at dir.
func (b *Box) emptied(ctx context.Context, dir string) error {
	wait := b.ServedWait
	if wait == 0 {
		wait = servedWait
	}
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	tick := time.NewTicker(servedPoll)
	defer tick.Stop()
	for {
		left, err := populated(dir)
		if err != nil || !left {
			return err
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("processes are still left in %s", dir)
		case <-tick.C:
		}
	}
}
