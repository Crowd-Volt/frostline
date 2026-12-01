package hostfacts

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
	"frostline/ports"
)

// FileWatch is ports.FileWatch on a Linux host: the core's own account looks at the path, as the CLI's step did.
type FileWatch struct {
	// State is the box's state folder; its devices are under frostline-agent/devices.
	State string
}

var _ ports.FileWatch = FileWatch{}

// Look implements ports.FileWatch: the path is resolved (links followed, ~ expanded) and what is there is opened once, by that
// resolved name with no link allowed in it; the answer's Real is the path of what was opened and its size is the opened file's own,
// so what is judged and what is measured are one object whatever is swapped for a link meanwhile (a swapped folder fails the open and
// the next look sees the new state).
func (FileWatch) Look(path string) ports.FileLook {
	resolved := realpath(expandUser(path))
	out := ports.FileLook{Real: resolved, Account: accountName()}
	fd, err := unix.Openat2(unix.AT_FDCWD, resolved, &unix.OpenHow{Flags: unix.O_PATH | unix.O_CLOEXEC,
		Resolve: unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS})
	switch {
	case err == nil:
		defer func() { _ = unix.Close(fd) }()
		var st unix.Stat_t
		if unix.Fstat(fd, &st) == nil {
			out.Exists, out.Bytes = true, st.Size
		}
		if opened, lerr := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fd)); lerr == nil && strings.HasPrefix(opened, "/") {
			out.Real = opened
		}
	case errors.Is(err, unix.EACCES) || errors.Is(err, unix.EPERM):
		out.Denied = true
	case errors.Is(err, fs.ErrNotExist) || errors.Is(err, unix.ELOOP):
	default:
		var errno syscall.Errno
		if errors.As(err, &errno) {
			out.Errno = int(errno)
		}
	}
	return out
}

// DeviceTrees implements ports.FileWatch.
func (f FileWatch) DeviceTrees() (map[string]string, error) {
	dir := filepath.Join(statelayout.AgentRoot(f.State), "devices")
	entries, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return map[string]string{}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("list the devices: %w", err)
	}
	out := make(map[string]string, len(entries))
	for _, e := range entries {
		out[e.Name()] = realpath(filepath.Join(dir, e.Name()))
	}
	return out, nil
}

func accountName() string {
	if u, err := user.Current(); err == nil && u.Username != "" {
		return u.Username
	}
	return fmt.Sprint(os.Geteuid())
}

// expandUser is Python's os.path.expanduser: a leading ~ or ~name is that account's home, a name that is no account stays as written.
func expandUser(path string) string {
	if !strings.HasPrefix(path, "~") {
		return path
	}
	name, rest, _ := strings.Cut(path[1:], "/")
	var home string
	if name == "" {
		home, _ = os.UserHomeDir()
	} else if u, err := user.Lookup(name); err == nil {
		home = u.HomeDir
	}
	if home == "" {
		return path
	}
	if rest == "" && !strings.HasSuffix(path, "/") {
		return home
	}
	return strings.TrimRight(home, "/") + "/" + rest
}

// realpath is Python's os.path.realpath (not strict): every link of the path that exists is followed, and what does not exist stays
// as written below the last thing that does. A loop of links, which resolves nothing, is left as written below the folder that holds it.
func realpath(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return filepath.Clean(path)
	}
	rest := ""
	for cur := abs; ; {
		if resolved, err := filepath.EvalSymlinks(cur); err == nil {
			return filepath.Join(resolved, rest)
		}
		parent := filepath.Dir(cur)
		if parent == cur {
			return abs
		}
		rest, cur = filepath.Join(filepath.Base(cur), rest), parent
	}
}
