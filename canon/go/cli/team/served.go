package team

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
	"frostline/internal/sampler"
)

// A member's served calls run as the service user, in the member's own slice of that user's systemd manager
// (stack/tools/frostline_served.py): an `up` in flight, and the supervisor, runner and resident worker each device leaves
// behind. They are not the member's processes and not in the member's units, so neither EndProcesses nor stopping a unit
// ends them.

const (
	// servedWait is how long the processes of a killed slice have to be gone: SIGKILL ends them at once unless one is stuck
	// in the kernel.
	servedWait = 10 * time.Second
	// servedLook is how often an account with no inotify instance left looks at the slice.
	servedLook = 100 * time.Millisecond
)

// serviceAccount is Frostline's service user, whose systemd manager holds the members' served slices.
func (b *Box) serviceAccount() (Account, error) {
	name, err := os.ReadFile(filepath.Join(b.Etc, "user"))
	if err != nil {
		return Account{}, fmt.Errorf("%w: cannot tell which account is Frostline's service user: %w", ErrTeam, err)
	}
	service, err := b.Lookup(strings.TrimSpace(string(name)))
	if err != nil {
		return Account{}, fmt.Errorf("%w: look up Frostline's service user: %w", ErrTeam, err)
	}
	return service, nil
}

// servedSliceName is the unit frostline_served.py puts a member's calls in.
func servedSliceName(member uint32) string { return fmt.Sprintf("frostline-served-%d.slice", member) }

// servedSlice is the cgroup of member's served slice.
func (b *Box) servedSlice(member uint32) (string, error) {
	service, err := b.serviceAccount()
	if err != nil {
		return "", err
	}
	root := b.CgroupRoot
	if root == "" {
		root = "/sys/fs/cgroup"
	}
	return filepath.Join(root, "user.slice", fmt.Sprintf("user-%d.slice", service.UID), fmt.Sprintf("user@%d.service", service.UID),
		"frostline.slice", "frostline-served.slice", servedSliceName(member)), nil
}

// servedDropIns is where `systemctl --user set-property --runtime` put the limits of member's served slice.
func (b *Box) servedDropIns(service Account, member uint32) string {
	root := b.RuntimeRoot
	if root == "" {
		root = "/run/user"
	}
	return filepath.Join(root, strconv.FormatUint(uint64(service.UID), 10), "systemd", "user.control", servedSliceName(member)+".d")
}

// servedLeft is what is left of member's served slice: its cgroup, its limit drop-ins, or both.
func (b *Box) servedLeft(member uint32) ([]string, error) {
	service, err := b.serviceAccount()
	if err != nil {
		return nil, err
	}
	cgroup, err := b.servedSlice(member)
	if err != nil {
		return nil, err
	}
	var left []string
	for _, path := range []string{cgroup, b.servedDropIns(service, member)} {
		switch _, serr := os.Lstat(path); {
		case serr == nil:
			left = append(left, path)
		case !errors.Is(serr, fs.ErrNotExist):
			return nil, fmt.Errorf("%w: cannot look for %s: %w", ErrTeam, path, serr)
		}
	}
	return left, nil
}

// dropServedSlice removes member's served slice from the service user's manager, which has no process in it any more: it
// stops the slice and reverts it, which deletes the limits set on it. Without both, the manager keeps an empty slice with
// those limits until it restarts, and a later account with the same uid would start under them. What systemctl says
// counts only when something is left: there is nothing to stop for a member who never used a served device.
func (b *Box) dropServedSlice(ctx context.Context, member uint32) error {
	left, err := b.servedLeft(member)
	if err != nil || len(left) == 0 {
		return err
	}
	service, err := b.serviceAccount()
	if err != nil {
		return err
	}
	name := servedSliceName(member)
	failed := errors.Join(b.UserSystemctl(ctx, service, "stop", name), b.UserSystemctl(ctx, service, "revert", name))
	if left, err = b.servedLeft(member); err != nil {
		return err
	}
	if len(left) > 0 {
		return fmt.Errorf("%w: %s is still there after stop and revert (%s): %w", ErrTeam, name, strings.Join(left, ", "),
			errors.Join(errServedLeft, failed))
	}
	return nil
}

var errServedLeft = errors.New("the served slice was not removed")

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
	doc, err := os.ReadFile(filepath.Join(dir, "cgroup.events")) // #nosec G304 -- a cgroup file under a fixed path
	if gone(dir, err) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("read the state of %s: %w", filepath.Base(dir), err)
	}
	for line := range strings.Lines(string(doc)) {
		switch strings.TrimSpace(line) {
		case "populated 0":
			return false, nil
		case "populated 1":
			return true, nil
		}
	}
	return false, fmt.Errorf("read the state of %s: cgroup.events does not say whether it is populated", filepath.Base(dir))
}

// emptied waits, at most b.ServedWait, until no process is left in the cgroup at dir. The kernel says when the cgroup's
// populated flag changes (a change of cgroup.events, which inotify reports), so nothing looks at it on a timer.
func (b *Box) emptied(ctx context.Context, dir string) error {
	wait := b.ServedWait
	if wait == 0 {
		wait = servedWait
	}
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	watch, err := events.WatchPath(filepath.Join(dir, "cgroup.events"), events.Modified) // before the first read: no change is missed
	if err != nil && gone(dir, errors.Unwrap(err)) {
		return nil
	}
	var waiter *events.Waiter
	if err == nil {
		defer watch.Close()
		if waiter, err = events.New(); err == nil {
			defer waiter.Close()
		}
	}
	again := sampler.Steps(sampler.NoInotify, servedLook)
	for {
		left, perr := populated(dir)
		if perr != nil || !left {
			return perr
		}
		if err != nil || watch == nil || waiter == nil { // no inotify instance to be had: look again after a pause
			if again.Wait(ctx) != nil {
				return fmt.Errorf("processes are still left in %s", dir)
			}
			continue
		}
		waiter.Reset()
		waiter.Add(watch.Fd(), unix.POLLIN)
		if _, werr := waiter.Wait(ctx, time.Time{}); werr != nil {
			return fmt.Errorf("processes are still left in %s", dir)
		}
		watch.Drain()
	}
}
