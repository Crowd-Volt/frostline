package artifacts

import (
	"os"
	"strings"

	"golang.org/x/sys/unix"
)

const (
	// openDir and openFile are frostline_artifacts.OPEN_DIR and OPEN_FILE: never a link, and a FIFO never blocks.
	openDir  = unix.O_RDONLY | unix.O_NOFOLLOW | unix.O_DIRECTORY | unix.O_CLOEXEC
	openFile = unix.O_RDONLY | unix.O_NOFOLLOW | unix.O_NONBLOCK | unix.O_CLOEXEC
)

// openPath is frostline_artifacts.open_path: root, then each name below it opened from its parent's descriptor without following
// a link, the last with flags, so a name changed meanwhile cannot lead the lookup out of root.
func openPath(root string, names []string, flags int) (int, error) {
	fd, err := unix.Open(root, openDir, 0)
	if err != nil {
		return -1, &os.PathError{Op: "open", Path: root, Err: err}
	}
	for i, name := range names {
		mode := openDir
		if i == len(names)-1 {
			mode = flags
		}
		if name == "" || name == "." || name == ".." || strings.Contains(name, "/") {
			closeFD(fd)
			return -1, errUnsafe
		}
		next, err := unix.Openat(fd, name, mode, 0)
		closeFD(fd)
		if err != nil {
			return -1, &os.PathError{Op: "open", Path: name, Err: err}
		}
		fd = next
	}
	return fd, nil
}

// openAt opens one entry of the folder at fd as openPath opens a file: never a link, never blocking.
func openAt(fd int, name string) (int, error) {
	child, err := unix.Openat(fd, name, openFile, 0)
	if err != nil {
		return -1, &os.PathError{Op: "open", Path: name, Err: err}
	}
	return child, nil
}

// listFD is os.scandir(fd): the names of the folder at fd in the folder's own order.
func listFD(fd int) ([]string, error) {
	dup, err := unix.Dup(fd)
	if err != nil {
		return nil, &os.PathError{Op: "dup", Path: "artifact folder", Err: err}
	}
	unix.CloseOnExec(dup)
	dir := os.NewFile(uintptr(dup), "artifact folder") // #nosec G115 -- a descriptor the kernel just gave
	defer func() { _ = dir.Close() }()
	entries, err := dir.ReadDir(-1)
	if err != nil {
		return nil, err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	names := make([]string, len(entries))
	for i, entry := range entries {
		names[i] = entry.Name()
	}
	return names, nil
}

func closeFD(fd int) { _ = unix.Close(fd) }

func isRegular(fd int) bool {
	var st unix.Stat_t
	return unix.Fstat(fd, &st) == nil && st.Mode&unix.S_IFMT == unix.S_IFREG
}

// parts are a path's components as pathlib reads them: "/" first for an absolute path, no empty or "." component (".." stays).
func parts(path string) []string {
	var out []string
	if strings.HasPrefix(path, "/") {
		out = append(out, "/")
	}
	for _, part := range strings.Split(path, "/") {
		if part != "" && part != "." {
			out = append(out, part)
		}
	}
	return out
}

// pathlibString is str(Path) of parts.
func pathlibString(components []string) string {
	if len(components) > 0 && components[0] == "/" {
		return "/" + strings.Join(components[1:], "/")
	}
	if len(components) == 0 {
		return "."
	}
	return strings.Join(components, "/")
}

// realpath is os.path.realpath(path, strict=False) of an absolute path: each link on it resolved, a missing name kept as it is.
func realpath(path string) string {
	resolved, _ := joinRealpath("", path, map[string]*string{})
	return resolved
}

// joinRealpath is posixpath._joinrealpath, not strict.
func joinRealpath(path, rest string, seen map[string]*string) (string, bool) {
	if strings.HasPrefix(rest, "/") {
		rest, path = rest[1:], "/"
	}
	for rest != "" {
		var name string
		name, rest, _ = strings.Cut(rest, "/")
		if name == "" || name == "." {
			continue
		}
		if name == ".." {
			if path == "" {
				path = ".."
				continue
			}
			var last string
			path, last = splitPath(path)
			if last == ".." {
				path = joinPath(joinPath(path, ".."), "..")
			}
			continue
		}
		next := joinPath(path, name)
		info, err := os.Lstat(next)
		if err != nil || info.Mode()&os.ModeSymlink == 0 {
			path = next
			continue
		}
		if cached, known := seen[next]; known {
			if cached != nil {
				path = *cached
				continue
			}
			return joinPath(next, rest), false // a link loop
		}
		seen[next] = nil
		target, err := os.Readlink(next)
		if err != nil {
			return joinPath(next, rest), false
		}
		var ok bool
		path, ok = joinRealpath(path, target, seen)
		if !ok {
			return joinPath(path, rest), false
		}
		resolved := path
		seen[next] = &resolved
	}
	return path, true
}

// splitPath is posixpath.split: the head without its trailing slashes (unless it is all slashes), and the tail.
func splitPath(p string) (string, string) {
	i := strings.LastIndex(p, "/") + 1
	head, tail := p[:i], p[i:]
	if head != "" && head != strings.Repeat("/", len(head)) {
		head = strings.TrimRight(head, "/")
	}
	return head, tail
}

// joinPath is posixpath.join of two components.
func joinPath(a, b string) string {
	switch {
	case strings.HasPrefix(b, "/"):
		return b
	case a == "" || strings.HasSuffix(a, "/"):
		return a + b
	}
	return a + "/" + b
}
