//go:build linux

package saveddata

import (
	"context"
	"errors"
	"fmt"
	"path"
	"slices"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// What a clone keeps, and what it deliberately does not (frostline_cow, review of #1140):
//   - Every user.* extended attribute, on files, directories and links. security.* (a capability grants privilege like a setuid bit,
//     and a label belongs to the host), trusted.* and system.* (a POSIX ACL: the mode bits are the clone's access rules) are not
//     copied and are counted as skipped; a user.* value the destination refuses is counted as dropped, never silent.
//   - Mode bits except setuid and setgid (an app-controlled file never becomes privileged), and times.
//   - Links verbatim when they stay inside the home, or are absolute links into /Volumes/SystemRoot/ (the guest's name for the
//     host's file system). Any other absolute link, a link that leaves the home, a chain or a loop, and a link into the
//     launch-local var are refused.
const (
	maxDepth      = 256
	maxEntries    = 2_000_000 // files, folders and links in one home: a home of millions of empty files would take the box's inodes
	guestHostRoot = "/Volumes/SystemRoot/"
	userXattr     = "user."
	maxLinkSteps  = 40
	chunk         = 1 << 20
	omittedVar    = "../../shared-resources/var"
)

var cloneModes = []string{"reflink", "copy_file_range", "copy"} //nolint:gochecknoglobals // a fixed order, best first

type cloneError struct{ msg string }

func (e *cloneError) Error() string { return e.msg }

// limitError is a clone that passed its limit.
type limitError struct{ size, limit int64 }

func (e *limitError) Error() string {
	return fmt.Sprintf("the saved data exceeds the limit of %d bytes", e.limit)
}

type cloner struct {
	started time.Time
	ctx     context.Context //nolint:containedctx // one clone's own
	links   map[string]string
	report  ports.CloneReport
	mode    int
	limit   int64
	hasVar  bool
	dirs    int64
}

// cloneTree populates the new folder destination (made here, 0700) with a copy of the tree at source, never following a link. Its
// caller publishes it and removes a failed stage.
func cloneTree(ctx context.Context, source, destination string, limit int64) (ports.CloneReport, error) {
	c := &cloner{ctx: ctx, limit: limit, links: map[string]string{}, started: time.Now()}
	src, err := unix.Open(source, dirFlags, 0)
	if err != nil {
		return c.report, fmt.Errorf("open the saved home: %w", err)
	}
	defer closeFD(src)
	var info unix.Stat_t
	if xerr := unix.Fstat(src, &info); xerr != nil {
		return c.report, fmt.Errorf("stat the saved home: %w", xerr)
	}
	if xerr := unix.Mkdir(destination, 0o700); xerr != nil {
		return c.report, fmt.Errorf("make the clone: %w", xerr)
	}
	dst, err := unix.Open(destination, dirFlags, 0)
	if err != nil {
		return c.report, fmt.Errorf("open the clone: %w", err)
	}
	defer closeFD(dst)
	if err := c.dir(src, dst, nil, 0); err != nil {
		return c.report, err
	}
	if err := c.validateLinks(); err != nil {
		return c.report, err
	}
	if err := c.xattrs(src, dst); err != nil {
		return c.report, err
	}
	if err := finish(dst, &info); err != nil {
		return c.report, err
	}
	c.report.CloneMode = cloneModes[c.mode]
	if c.report.Files == 0 {
		c.report.CloneMode = "empty" // nothing was cloned: do not claim a reflink
	}
	c.report.MS = float64(time.Since(c.started).Microseconds()) / 1000
	return c.report, nil
}

// finish applies the mode (without setuid or setgid) and the times of info to the folder or file fd.
func finish(fd int, info *unix.Stat_t) error {
	if err := unix.Fchmod(fd, info.Mode&0o1777); err != nil {
		return fmt.Errorf("set a mode: %w", err)
	}
	return touch(fd, info)
}

func touch(fd int, info *unix.Stat_t) error {
	ts := []unix.Timespec{info.Atim, info.Mtim}
	if err := unix.UtimesNano(fmt.Sprintf("/proc/self/fd/%d", fd), ts); err != nil {
		return fmt.Errorf("set the times: %w", err)
	}
	return nil
}

func (c *cloner) count(size int64) error {
	c.report.Files++
	if c.report.Files+c.dirs > maxEntries {
		return &cloneError{fmt.Sprintf("saved data holds more than %d entries", maxEntries)}
	}
	c.report.Bytes += size
	if c.limit > 0 && c.report.Bytes > c.limit {
		return &limitError{size: c.report.Bytes, limit: c.limit}
	}
	return nil
}

func (c *cloner) dir(src, dst int, rel []string, depth int) error {
	if depth > maxDepth {
		return &cloneError{fmt.Sprintf("saved data nests deeper than %d directories", maxDepth)}
	}
	entries, err := listDir(src)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if xerr := c.ctx.Err(); xerr != nil {
			return fmt.Errorf("the clone was cancelled: %w", xerr)
		}
		var info unix.Stat_t
		if xerr := unix.Fstatat(src, e.name, &info, unix.AT_SYMLINK_NOFOLLOW); xerr != nil {
			return fmt.Errorf("stat %s: %w", e.name, xerr)
		}
		switch info.Mode & unix.S_IFMT {
		case unix.S_IFDIR:
			err = c.subdir(src, dst, e.name, rel, depth, &info)
		case unix.S_IFREG:
			err = c.file(src, dst, e.name)
		case unix.S_IFLNK:
			err = c.link(src, dst, e.name, rel, &info)
		default:
			err = &cloneError{"special file in saved data: " + e.name}
		}
		if err != nil {
			return err
		}
	}
	return nil
}

func (c *cloner) subdir(src, dst int, name string, rel []string, depth int, info *unix.Stat_t) error {
	if c.dirs++; c.report.Files+c.dirs > maxEntries {
		return &cloneError{fmt.Sprintf("saved data holds more than %d entries", maxEntries)}
	}
	if err := unix.Mkdirat(dst, name, 0o700); err != nil {
		return fmt.Errorf("make %s: %w", name, err)
	}
	child, err := openDirAt(src, name)
	if err != nil {
		return err
	}
	defer closeFD(child)
	target, err := openDirAt(dst, name)
	if err != nil {
		return err
	}
	defer closeFD(target)
	if err := c.dir(child, target, append(slices.Clone(rel), name), depth+1); err != nil {
		return err
	}
	if err := c.xattrs(child, target); err != nil { // while the folder is still ours (0700)
		return err
	}
	return finish(target, info)
}

func (c *cloner) file(src, dst int, name string) error {
	// Inspect the opened object before opening it for I/O: a rename can swap the entry after the listing, for a FIFO or a device node.
	held, err := unix.Openat(src, name, unix.O_PATH|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("open %s: %w", name, err)
	}
	defer closeFD(held)
	var info unix.Stat_t
	if xerr := unix.Fstat(held, &info); xerr != nil {
		return fmt.Errorf("stat %s: %w", name, xerr)
	}
	if info.Mode&unix.S_IFMT != unix.S_IFREG {
		return &cloneError{"source entry changed type: " + name}
	}
	if xerr := c.count(info.Size); xerr != nil {
		return xerr
	}
	in, err := unix.Open(fmt.Sprintf("/proc/self/fd/%d", held), unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("open %s: %w", name, err)
	}
	defer closeFD(in)
	// 0600 until the source's own mode is applied: the umask of the caller decides nothing here
	out, err := unix.Openat(dst, name, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("create %s: %w", name, err)
	}
	defer closeFD(out)
	mode, err := transfer(in, out, info.Size)
	if err != nil {
		return err
	}
	var done unix.Stat_t
	if err := unix.Fstat(out, &done); err != nil || done.Size != info.Size {
		return &cloneError{"a source file changed size during the clone"}
	}
	if err := c.xattrs(in, out); err != nil { // before the mode: a read-only source file would refuse them
		return err
	}
	if err := finish(out, &info); err != nil {
		return err
	}
	c.mode = max(c.mode, slices.Index(cloneModes, mode))
	return nil
}

// isUnsupported says a file system cannot do what was asked (a reflink across devices, copy_file_range on this kernel): the next
// way of copying is tried.
func isUnsupported(err error) bool {
	return errors.Is(err, unix.EXDEV) || errors.Is(err, unix.EOPNOTSUPP) || errors.Is(err, unix.EINVAL) || errors.Is(err, unix.ENOTTY) ||
		errors.Is(err, unix.ENOSYS)
}

// transfer copies size bytes from in to out as cheaply as the file system allows: a reflink, else copy_file_range, else a copy.
func transfer(in, out int, size int64) (string, error) {
	err := unix.IoctlFileClone(out, in)
	if err == nil {
		return "reflink", nil
	}
	if !isUnsupported(err) {
		return "", fmt.Errorf("clone a file: %w", err)
	}
	left := size
	for left > 0 {
		n, cerr := unix.CopyFileRange(in, nil, out, nil, int(min(left, 16*chunk)), 0)
		if cerr != nil {
			if !isUnsupported(cerr) {
				return "", fmt.Errorf("copy a file: %w", cerr)
			}
			break
		}
		if n == 0 {
			break
		}
		left -= int64(n)
	}
	if left == 0 {
		return "copy_file_range", nil
	}
	buf := make([]byte, min(left, chunk))
	for left > 0 {
		n, rerr := unix.Read(in, buf[:min(left, int64(len(buf)))])
		if rerr != nil {
			return "", fmt.Errorf("read a file: %w", rerr)
		}
		if n == 0 {
			return "", &cloneError{"a source file shrank during the clone"}
		}
		for off := 0; off < n; {
			w, werr := unix.Write(out, buf[off:n])
			if werr != nil {
				return "", fmt.Errorf("write a file: %w", werr)
			}
			off += w
		}
		left -= int64(n)
	}
	return "copy", nil
}

func (c *cloner) link(src, dst int, name string, rel []string, info *unix.Stat_t) error {
	buf := make([]byte, unix.PathMax+1)
	n, err := unix.Readlinkat(src, name, buf)
	if err != nil {
		return fmt.Errorf("read a link: %w", err)
	}
	value := string(buf[:n])
	here := path.Join(append(slices.Clone(rel), name)...)
	if here == "var" && value == omittedVar {
		c.hasVar = true
		return nil // the runner generates this launch-local link
	}
	if err := c.count(int64(len(value))); err != nil {
		return err
	}
	if err := unix.Symlinkat(value, dst, name); err != nil {
		return fmt.Errorf("make a link: %w", err)
	}
	if err := c.linkXattrs(fmt.Sprintf("/proc/self/fd/%d/%s", src, name), fmt.Sprintf("/proc/self/fd/%d/%s", dst, name)); err != nil {
		return err
	}
	ts := []unix.Timespec{info.Atim, info.Mtim}
	if err := unix.UtimesNanoAt(dst, name, ts, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return fmt.Errorf("set the times of a link: %w", err)
	}
	c.links[here] = value
	return nil
}

// validateLinks resolves every link in the clone's own namespace, never looking up a path outside it.
func (c *cloner) validateLinks() error {
	for here, value := range c.links {
		parts := strings.Split(here, "/")
		parts = parts[:len(parts)-1]
		var remaining []string
		expansions := 0
		val := value
		for {
			if val != "" {
				expansions++
				if strings.HasPrefix(val, "/") {
					if guestHostPath(val) {
						break // leaves the clone's namespace for the guest's host root: nothing to resolve here
					}
					return &cloneError{"unsafe symlink in saved data: " + here}
				}
				if expansions > maxLinkSteps {
					return &cloneError{"unsafe symlink in saved data: " + here}
				}
				remaining = append(splitParts(val), remaining...)
			}
			if len(remaining) == 0 {
				break
			}
			part := remaining[0]
			remaining = remaining[1:]
			val = ""
			if part == ".." {
				if len(parts) == 0 {
					return &cloneError{"symlink escapes saved data: " + here}
				}
				parts = parts[:len(parts)-1]
				continue
			}
			if len(parts) == 0 && part == "var" && c.hasVar {
				return &cloneError{"symlink points into launch-local var: " + here}
			}
			if next, ok := c.links[path.Join(append(slices.Clone(parts), part)...)]; ok {
				val = next
				continue
			}
			parts = append(parts, part)
		}
	}
	return nil
}

func splitParts(v string) []string {
	var out []string
	for _, p := range strings.Split(v, "/") {
		if p != "" && p != "." {
			out = append(out, p)
		}
	}
	return out
}

func guestHostPath(v string) bool {
	return strings.HasPrefix(v, guestHostRoot) && !strings.ContainsRune(v, 0) && !slices.Contains(strings.Split(v, "/"), "..") && len(v) > len(guestHostRoot)
}

func tolerated(err error) bool {
	return errors.Is(err, unix.ENOTSUP) || errors.Is(err, unix.ENODATA) || errors.Is(err, unix.EPERM)
}

// xattrs copies the user.* attributes of the open object src to dst.
func (c *cloner) xattrs(src, dst int) error {
	size, err := unix.Flistxattr(src, nil)
	if err != nil {
		if tolerated(err) {
			return nil // the source file system keeps none
		}
		return fmt.Errorf("list attributes: %w", err)
	}
	if size == 0 {
		return nil
	}
	buf := make([]byte, size)
	if size, err = unix.Flistxattr(src, buf); err != nil {
		return fmt.Errorf("list attributes: %w", err)
	}
	for _, name := range strings.Split(strings.TrimRight(string(buf[:size]), "\x00"), "\x00") {
		if name == "" {
			continue
		}
		if !strings.HasPrefix(name, userXattr) {
			c.report.XattrsSkipped++
			continue
		}
		value, err := fgetxattr(src, name)
		if errors.Is(err, unix.ENODATA) {
			continue // removed meanwhile
		}
		if err != nil {
			return err
		}
		if err := unix.Fsetxattr(dst, name, value, 0); err != nil {
			if !errors.Is(err, unix.ENOTSUP) && !errors.Is(err, unix.EPERM) {
				return fmt.Errorf("set an attribute: %w", err)
			}
			c.report.XattrsDropped++
			continue
		}
		c.report.Xattrs++
		c.report.Bytes += int64(len(value))
	}
	return nil
}

func fgetxattr(fd int, name string) ([]byte, error) {
	size, err := unix.Fgetxattr(fd, name, nil)
	if err != nil {
		return nil, fmt.Errorf("read an attribute: %w", err)
	}
	buf := make([]byte, size)
	n, err := unix.Fgetxattr(fd, name, buf)
	if err != nil {
		return nil, fmt.Errorf("read an attribute: %w", err)
	}
	return buf[:n], nil
}

// linkXattrs copies the user.* attributes of a link, by the path of the link under the descriptor of its folder.
func (c *cloner) linkXattrs(src, dst string) error {
	size, err := unix.Llistxattr(src, nil)
	if err != nil {
		if tolerated(err) {
			return nil
		}
		return fmt.Errorf("list attributes: %w", err)
	}
	if size == 0 {
		return nil
	}
	buf := make([]byte, size)
	if size, err = unix.Llistxattr(src, buf); err != nil {
		return fmt.Errorf("list attributes: %w", err)
	}
	for _, name := range strings.Split(strings.TrimRight(string(buf[:size]), "\x00"), "\x00") {
		if name == "" {
			continue
		}
		if !strings.HasPrefix(name, userXattr) {
			c.report.XattrsSkipped++
			continue
		}
		n, err := unix.Lgetxattr(src, name, nil)
		if errors.Is(err, unix.ENODATA) {
			continue
		}
		if err != nil {
			return fmt.Errorf("read an attribute: %w", err)
		}
		value := make([]byte, n)
		if n, err = unix.Lgetxattr(src, name, value); err != nil {
			return fmt.Errorf("read an attribute: %w", err)
		}
		if err := unix.Lsetxattr(dst, name, value[:n], 0); err != nil {
			if !errors.Is(err, unix.ENOTSUP) && !errors.Is(err, unix.EPERM) {
				return fmt.Errorf("set an attribute: %w", err)
			}
			c.report.XattrsDropped++
			continue
		}
		c.report.Xattrs++
		c.report.Bytes += int64(n)
	}
	return nil
}
