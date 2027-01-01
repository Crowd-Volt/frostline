package hostfacts

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/domain/observe"
)

// A launch ends by its launch unit's cgroup (frostline_unit, root ruling 5 of 12-01): every process of a device is in one user
// unit, and run.sh with its monitor and the sampler each run in a scope named after it. Cleanup names no process: cgroup.kill,
// then a wait until cgroup.events says the cgroup is empty (an event, not a poll loop), then the unit's stop job, so its
// ExecStopPost has run. The Python module stays the supervisor's; this is the same for `down`, in the core.

// unitHelpers are what a launch runs outside its unit, each in a scope of its own: run.sh with its monitor, and the sampler.
var unitHelpers = [...]string{"run", "sample"} //nolint:gochecknoglobals // a fixed list, as frostline_unit.HELPERS

const (
	unitPrefix = "ios-linux-app-h85-I-"
	// unitStopWait is how long each cgroup gets to empty, and the unit's stop job to end (frostline_unit.stop's timeout).
	unitStopWait = 60 * time.Second
	// unitShowWait bounds a `systemctl --user show` and a reset-failed.
	unitShowWait = 10 * time.Second
	// unitListMax and unitArgvMax bound a listing: 40 rows of at most 160 characters of command line.
	unitListMax = 40
	unitArgvMax = 160
)

var (
	unitNameRE = regexp.MustCompile(`^ios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$`)
)

// Systemctl runs `systemctl --user ARGS` within timeout and answers its standard output and exit status. An error is a
// systemctl that could not be run or did not end in time.
type Systemctl func(ctx context.Context, timeout time.Duration, args ...string) (out, errOut string, status int, err error)

// UserSystemctl is Systemctl on the account's own user manager.
func UserSystemctl(ctx context.Context, timeout time.Duration, args ...string) (stdout, stderr string, status int, err error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "systemctl", append([]string{"--user"}, args...)...) //nolint:gosec // a launch unit's name the record holds, checked by unitNameRE
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	err = cmd.Run()
	var exit *exec.ExitError
	if errors.As(err, &exit) && ctx.Err() == nil {
		return out.String(), errOut.String(), exit.ExitCode(), nil
	}
	if err != nil {
		return "", "", -1, fmt.Errorf("systemctl --user %s: %w", strings.Join(args, " "), err)
	}
	return out.String(), errOut.String(), 0, nil
}

// unitStop is one launch's unit on a host: its cgroup tree under Root, its processes' command lines under Proc.
type unitStop struct {
	systemctl Systemctl
	name      string
	root      string
	proc      string
}

// helperScope is the scope of one of unitHelpers for the launch unit (frostline_unit.helper_scope).
func helperScope(unit, helper string) string {
	return "frostline-helper-" + strings.TrimPrefix(unit, unitPrefix) + "-" + helper + ".scope"
}

// group is the cgroup folder of a systemd unit, "" when nothing of it can be running (frostline_unit._group).
func (u *unitStop) group(ctx context.Context, full string) (string, error) {
	out, errOut, status, err := u.systemctl(ctx, unitShowWait, "show", "-p", "ControlGroup", "--value", full)
	if err != nil {
		return "", err
	}
	if status != 0 {
		tail := strings.TrimSpace(errOut)
		return "", fmt.Errorf("systemctl show %s: %s", full, tail[max(0, len(tail)-200):])
	}
	rel := strings.TrimSpace(out)
	if rel == "" {
		return "", nil
	}
	if !strings.HasPrefix(rel, "/") || rel[strings.LastIndexByte(rel, '/')+1:] != full {
		return "", fmt.Errorf("unexpected cgroup of %s: %q", full, rel)
	}
	path := u.root + rel
	if info, serr := os.Stat(path); serr != nil || !info.IsDir() {
		return "", nil //nolint:nilerr // a cgroup that is gone holds nothing
	}
	return path, nil
}

// cgroup is the launch unit's own cgroup folder (frostline_unit.cgroup).
func (u *unitStop) cgroup(ctx context.Context) (string, error) {
	if !unitNameRE.MatchString(u.name) {
		return "", fmt.Errorf("not a launch unit: %s", observe.PyRepr(u.name))
	}
	return u.group(ctx, u.name+".service")
}

// pids is every process of the cgroup and of the cgroups below it, sorted (frostline_unit.pids).
func pids(group string) []int {
	var out []int
	if group == "" {
		return out
	}
	_ = filepath.WalkDir(group, func(path string, d fs.DirEntry, err error) error {
		if err != nil || !d.IsDir() {
			return nil //nolint:nilerr // a cgroup removed while it is walked holds nothing
		}
		raw, rerr := os.ReadFile(filepath.Join(path, "cgroup.procs")) //nolint:gosec // a cgroup folder of the launch's unit
		if rerr != nil {
			return nil //nolint:nilerr // as above
		}
		var found []int
		for _, field := range strings.Fields(string(raw)) {
			pid, perr := strconv.Atoi(field)
			if perr != nil {
				return nil //nolint:nilerr // a list that is not pids is read as none, as a failed read
			}
			found = append(found, pid)
		}
		out = append(out, found...)
		return nil
	})
	slices.Sort(out)
	return out
}

// argv is a process's command line as frostline_unit._argv reads it: split at NUL, the last piece dropped.
func (u *unitStop) argv(pid int) []string {
	raw, err := os.ReadFile(filepath.Join(u.proc, strconv.Itoa(pid), "cmdline")) //nolint:gosec // /proc of a launch's process
	if err != nil {
		return nil
	}
	parts := bytes.Split(raw, []byte{0})
	out := make([]string, 0, len(parts))
	for _, p := range parts[:len(parts)-1] {
		out = append(out, replaceInvalid(p))
	}
	return out
}

// replaceInvalid decodes UTF-8 with each byte that is not part of a character read as U+FFFD.
func replaceInvalid(b []byte) string {
	if utf8.Valid(b) {
		return string(b)
	}
	var sb strings.Builder
	for len(b) > 0 {
		r, n := utf8.DecodeRune(b)
		sb.WriteRune(r)
		b = b[n:]
	}
	return sb.String()
}

// listing is `owned PID ARGV` for each process of the cgroup, at most unitListMax rows (frostline_unit.listing).
func (u *unitStop) listing(group string) []string {
	out := []string{}
	for _, pid := range pids(group) {
		line := []rune(strings.Join(u.argv(pid), " "))
		out = append(out, "owned "+strconv.Itoa(pid)+" "+string(line[:min(len(line), unitArgvMax)]))
		if len(out) == unitListMax {
			break
		}
	}
	return out
}

// inspect is what still runs of the launch: its unit and, with helpers, its helpers' scopes (frostline_unit.inspect). A
// session that never named a unit started nothing.
func (u *unitStop) inspect(ctx context.Context, helpers bool) ([]string, error) {
	rows := []string{}
	if u.name == "" {
		return rows, nil
	}
	group, err := u.cgroup(ctx)
	if err != nil {
		return nil, err
	}
	rows = append(rows, u.listing(group)...)
	if !helpers {
		return rows, nil
	}
	for _, helper := range unitHelpers {
		group, err := u.group(ctx, helperScope(u.name, helper))
		if err != nil {
			return nil, err
		}
		rows = append(rows, u.listing(group)...)
	}
	return rows, nil
}

// kill ends every process of the cgroup and waits until the kernel says it holds none, up to within (frostline_unit._kill).
// A cgroup that is gone has nothing to end.
func kill(ctx context.Context, group string, within time.Duration) error {
	if group == "" {
		return nil
	}
	f, err := os.OpenFile(filepath.Join(group, "cgroup.kill"), os.O_WRONLY|os.O_TRUNC, 0) //nolint:gosec // the launch unit's cgroup
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("kill the cgroup %s: %w", group, err)
	}
	_, werr := f.WriteString("1")
	if cerr := f.Close(); werr != nil || cerr != nil {
		return fmt.Errorf("kill the cgroup %s: %w", group, errors.Join(werr, cerr))
	}
	_, err = waitEmpty(ctx, group, within)
	return err
}

const lookAgain = 250 * time.Millisecond

// waitEmpty returns once cgroup.events says `populated 0` (the kernel raises POLLPRI on the file when that changes), after
// within, or when ctx ends; it reports whether the cgroup is empty (frostline_unit.wait_empty). A cgroup removed while it is
// watched is empty. The event is late when another came just before it, and lost when systemd removes the cgroup meanwhile: the file
// is read again every lookAgain all the same.
func waitEmpty(ctx context.Context, group string, within time.Duration) (bool, error) {
	fd, err := unix.Open(filepath.Join(group, "cgroup.events"), unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		if info, serr := os.Stat(group); serr == nil && info.IsDir() {
			return false, nil
		}
		return true, nil
	}
	defer func() { _ = unix.Close(fd) }()
	end := time.Now().Add(within)
	buf := make([]byte, 256)
	for {
		n, rerr := unix.Pread(fd, buf, 0)
		if rerr != nil || bytes.Contains(buf[:max(n, 0)], []byte("populated 0")) {
			return true, nil
		}
		left := time.Until(end)
		if left <= 0 {
			return false, nil
		}
		if _, err := waitFD(ctx, fd, unix.POLLPRI, min(left, lookAgain)); err != nil {
			return false, err
		}
	}
}

// stop ends the launch: what was still running when it was asked, and what is left (frostline_unit.stop). Safe to repeat. The
// helper scopes go first, so that none of them acts on the unit's end. Then the unit's stop job: systemd runs its ExecStopPost
// (the launch's own cleanup) and answers when that is over.
func (u *unitStop) stop(ctx context.Context, within time.Duration) (found, left []string, err error) {
	if u.name == "" {
		return []string{}, []string{}, nil
	}
	if found, err = u.inspect(ctx, true); err != nil {
		return nil, nil, err
	}
	for _, helper := range unitHelpers { // the helpers' scopes first, each ended as soon as it is found, then the unit
		group, gerr := u.group(ctx, helperScope(u.name, helper))
		if gerr != nil {
			return nil, nil, gerr
		}
		if kerr := kill(ctx, group, within); kerr != nil {
			return nil, nil, kerr
		}
	}
	own, err := u.cgroup(ctx)
	if err != nil {
		return nil, nil, err
	}
	if kerr := kill(ctx, own, within); kerr != nil {
		return nil, nil, kerr
	}
	if _, _, _, err = u.systemctl(ctx, within, "stop", u.name+".service"); err != nil {
		return nil, nil, err
	}
	if _, _, _, err = u.systemctl(ctx, unitShowWait, "reset-failed", u.name+".service"); err != nil {
		return nil, nil, err
	}
	if left, err = u.inspect(ctx, true); err != nil {
		return nil, nil, err
	}
	return found, left, nil
}

// waitFD waits until fd has one of events, after within, or when ctx ends; it reports whether fd is ready. The wait is woken by
// the file, not a timer; ctx's end is said through a pipe.
func waitFD(ctx context.Context, fd int, events int16, within time.Duration) (bool, error) {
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
		fds := []unix.PollFd{{Fd: int32(fd), Events: events}, {Fd: int32(wake[0]), Events: unix.POLLIN}} //nolint:gosec // descriptors fit int32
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
			return false, fmt.Errorf("waiting on a file: %w", ctx.Err())
		}
	}
}
