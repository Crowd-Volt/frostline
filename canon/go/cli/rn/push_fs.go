package rn

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"time"
)

// pushPyError is an error whose text is what the Python `frostline-rn` printed for the same failure, so the JSON answer of
// `rn push` reads the same. It keeps the real cause for errors.Is and errors.As.
type pushPyError struct {
	err error
	msg string
}

func (e *pushPyError) Error() string { return e.msg }
func (e *pushPyError) Unwrap() error { return e.err }

// pushValueErr is Python's ValueError: a refusal with its own message.
func pushValueErr(format string, args ...any) error {
	return &pushPyError{msg: fmt.Sprintf(format, args...)}
}

// pushOsErr is Python's OSError text for a Go filesystem or exec error: `[Errno 2] No such file or directory: 'path'`.
func pushOsErr(err error) error {
	if err == nil {
		return nil
	}
	var already *pushPyError
	if errors.As(err, &already) {
		return err
	}
	return &pushPyError{msg: pushOsMessage(err), err: err}
}

func pushOsMessage(err error) string {
	var execErr *exec.Error
	if errors.As(err, &execErr) && errors.Is(execErr.Err, exec.ErrNotFound) {
		return "[Errno 2] No such file or directory: " + pushPyRepr(execErr.Name)
	}
	var errno syscall.Errno
	if !errors.As(err, &errno) {
		return err.Error()
	}
	text := errno.Error()
	if text != "" {
		text = strings.ToUpper(text[:1]) + text[1:]
	}
	head := fmt.Sprintf("[Errno %d] %s", int(errno), text)
	var pathErr *fs.PathError
	var linkErr *os.LinkError
	switch {
	case errors.As(err, &pathErr):
		return head + ": " + pushPyRepr(pathErr.Path)
	case errors.As(err, &linkErr):
		return head + ": " + pushPyRepr(linkErr.Old) + " -> " + pushPyRepr(linkErr.New)
	default:
		return head
	}
}

// pushPyRepr is Python's repr of a str.
func pushPyRepr(s string) string {
	quote := byte('\'')
	if strings.Contains(s, "'") && !strings.Contains(s, `"`) {
		quote = '"'
	}
	var b strings.Builder
	b.WriteByte(quote)
	for _, r := range s {
		switch {
		case r == rune(quote) || r == '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&b, `\x%02x`, r)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte(quote)
	return b.String()
}

func pushPyListRepr(argv []string) string {
	parts := make([]string, len(argv))
	for i, a := range argv {
		parts[i] = pushPyRepr(a)
	}
	return "[" + strings.Join(parts, ", ") + "]"
}

// pushOpen opens one of the caller's own project, shell or cache files. It is the only open in the push workflow.
func pushOpen(path string, flag int, perm os.FileMode) (*os.File, error) {
	return os.OpenFile(path, flag, perm) //nolint:gosec // the caller's own project, shell and cache files, as the Python opened them
}

// pushReadlink reads the target of one of the caller's own shell links.
func pushReadlink(path string) (string, error) {
	return os.Readlink(path)
}

func pushCloseQuiet(c io.Closer) { _ = c.Close() }

func pushReadFile(path string) ([]byte, error) {
	f, err := pushOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, err
	}
	defer pushCloseQuiet(f)
	return io.ReadAll(f)
}

// pushReadDir lists a folder, sorted by name.
func pushReadDir(path string) ([]fs.DirEntry, error) {
	f, err := pushOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, err
	}
	defer pushCloseQuiet(f)
	entries, err := f.ReadDir(-1)
	if err != nil {
		return nil, &fs.PathError{Op: "scandir", Path: path, Err: pushPathErrno(err)}
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	return entries, nil
}

func pushPathErrno(err error) error {
	var pe *fs.PathError
	if errors.As(err, &pe) {
		return pe.Err
	}
	return err
}

func pushHashFile(path string) (string, error) {
	f, err := pushOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return "", err
	}
	defer pushCloseQuiet(f)
	sum := sha256.New()
	if _, err := io.Copy(sum, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

// pushPrefix reads up to n leading bytes of a file, as Python's read(n) does.
func pushPrefix(path string, n int) ([]byte, error) {
	f, err := pushOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, err
	}
	defer pushCloseQuiet(f)
	buf := make([]byte, n)
	got, err := io.ReadFull(f, buf)
	if err != nil && !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return nil, err
	}
	return buf[:got], nil
}

func pushIsFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info != nil && info.Mode().IsRegular()
}

func pushIsDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info != nil && info.IsDir()
}

func pushExists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

func pushIsSymlink(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info != nil && info.Mode()&fs.ModeSymlink != 0
}

// pushPyExpandUser is Path.expanduser for `~` and `~/x` and `~name/x`.
func pushPyExpandUser(p string) string {
	if !strings.HasPrefix(p, "~") {
		return p
	}
	name, rest, _ := strings.Cut(p[1:], "/")
	var home string
	if name == "" {
		home = os.Getenv("HOME")
		if home == "" {
			if u, err := user.Current(); err == nil {
				home = u.HomeDir
			}
		}
	} else if u, err := user.Lookup(name); err == nil {
		home = u.HomeDir
	}
	if home == "" {
		return p
	}
	home = strings.TrimRight(home, "/")
	if rest == "" && !strings.HasSuffix(p, "/") {
		return home
	}
	return home + "/" + rest
}

// pushPyResolve is Path.resolve(): the absolute path with every link followed, as far as the path exists (posixpath.realpath).
func pushPyResolve(p string) (string, error) {
	if !filepath.IsAbs(p) {
		wd, err := os.Getwd()
		if err != nil {
			return "", pushOsErr(err)
		}
		p = wd + "/" + p
	}
	return pushRealpath(p), nil
}

func pushRealpath(p string) string {
	pending := strings.Split(p, "/")
	resolved := "/"
	follows := 0
	for len(pending) > 0 {
		comp := pending[0]
		pending = pending[1:]
		switch comp {
		case "", ".":
			continue
		case "..":
			resolved = filepath.Dir(resolved)
			continue
		}
		candidate := strings.TrimRight(resolved, "/") + "/" + comp
		info, err := os.Lstat(candidate)
		if err != nil || info.Mode()&fs.ModeSymlink == 0 {
			resolved = candidate
			continue
		}
		follows++
		target, err := pushReadlink(candidate)
		if err != nil || follows > 255 {
			resolved = candidate
			continue
		}
		if strings.HasPrefix(target, "/") {
			resolved = "/"
		}
		pending = append(strings.Split(target, "/"), pending...)
	}
	return resolved
}

// pushIsRelativeTo is PurePath.is_relative_to: lexical, on whole components.
func pushIsRelativeTo(p, base string) bool {
	return p == base || strings.HasPrefix(p, strings.TrimRight(base, "/")+"/")
}

// pushPySuffix is PurePath.suffix of the last component.
func pushPySuffix(p string) string {
	name := filepath.Base(p)
	i := strings.LastIndexByte(name, '.')
	if i <= 0 || i == len(name)-1 {
		return ""
	}
	return name[i:]
}

// pushTreeEntry is one entry of a recursive listing, with its own (not followed) type.
type pushTreeEntry struct {
	rel  string
	mode fs.FileMode
}

func (e pushTreeEntry) isLink() bool { return e.mode&fs.ModeSymlink != 0 }
func (e pushTreeEntry) isDir() bool  { return e.mode.IsDir() }

// pushWalkTree is Path.rglob('*') without sorting: every entry under root, parents first, never descending a link. A folder that
// cannot be read, or that vanished, is skipped as pathlib skips it.
func pushWalkTree(root string) ([]pushTreeEntry, error) {
	var found []pushTreeEntry
	var visit func(dir, rel string) error
	visit = func(dir, rel string) error {
		entries, err := pushReadDir(dir)
		if err != nil {
			if errors.Is(err, fs.ErrPermission) || errors.Is(err, fs.ErrNotExist) {
				return nil
			}
			return err
		}
		for _, entry := range entries {
			name := entry.Name()
			childRel := name
			if rel != "" {
				childRel = rel + "/" + name
			}
			info, err := entry.Info()
			if err != nil {
				if errors.Is(err, fs.ErrNotExist) {
					continue
				}
				return err
			}
			found = append(found, pushTreeEntry{rel: childRel, mode: info.Mode()})
			if info.IsDir() {
				if err := visit(dir+"/"+name, childRel); err != nil {
					return err
				}
			}
		}
		return nil
	}
	if err := visit(strings.TrimRight(root, "/"), ""); err != nil {
		return nil, err
	}
	return found, nil
}

// pushCopyTree is shutil.copytree(src, dst, symlinks=True): links stay links, modes and times are kept, dst must not exist.
func pushCopyTree(src, dst string) error {
	info, err := os.Lstat(src)
	if err != nil {
		return err
	}
	err = os.Mkdir(dst, 0o700)
	if err != nil {
		return err
	}
	entries, err := pushReadDir(src)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		from, to := src+"/"+entry.Name(), dst+"/"+entry.Name()
		kind, err := entry.Info()
		if err != nil {
			return err
		}
		switch mode := kind.Mode(); {
		case mode&fs.ModeSymlink != 0:
			link, err := pushReadlink(from)
			if err != nil {
				return err
			}
			if err := os.Symlink(link, to); err != nil {
				return err
			}
		case mode.IsDir():
			if err := pushCopyTree(from, to); err != nil {
				return err
			}
		case mode.IsRegular():
			if err := pushCopyFile(from, to, kind); err != nil {
				return err
			}
		default:
			return &pushPyError{msg: fmt.Sprintf("`%s` is a special file", from)}
		}
	}
	return pushCopyStat(info, dst)
}

const pushKeptModes = fs.ModePerm | fs.ModeSetuid | fs.ModeSetgid | fs.ModeSticky

func pushCopyStat(info fs.FileInfo, dst string) error {
	if err := os.Chmod(dst, info.Mode()&pushKeptModes); err != nil { //nolint:gosec // the copy keeps the source's own modes
		return err
	}
	return os.Chtimes(dst, info.ModTime(), info.ModTime())
}

// pushCopyFile is shutil.copy2: the bytes, then the mode and times of the source.
func pushCopyFile(src, dst string, info fs.FileInfo) error {
	in, err := pushOpen(src, os.O_RDONLY, 0)
	if err != nil {
		return err
	}
	defer pushCloseQuiet(in)
	out, err := pushOpen(dst, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		pushCloseQuiet(out)
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	return pushCopyStat(info, dst)
}

// pushReplaceFile is shutil.copyfile: the bytes of src into the existing dst, keeping dst's own mode.
func pushReplaceFile(src, dst string) error {
	in, err := pushOpen(src, os.O_RDONLY, 0)
	if err != nil {
		return err
	}
	defer pushCloseQuiet(in)
	out, err := pushOpen(dst, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		pushCloseQuiet(out)
		return err
	}
	return out.Close()
}

// pushForceRemoveAll is shutil.rmtree for a scratch tree: a folder the copy left unwritable is opened up and the removal tried again.
func pushForceRemoveAll(path string) error {
	if err := os.RemoveAll(path); err == nil {
		return nil
	}
	entries, err := pushWalkTree(path)
	if err == nil {
		for _, e := range entries {
			if e.isDir() {
				_ = os.Chmod(path+"/"+e.rel, 0o700) //nolint:gosec // our own scratch folder
			}
		}
	}
	_ = os.Chmod(path, 0o700) //nolint:gosec // our own scratch folder
	return os.RemoveAll(path)
}

// pushRun is subprocess.run(check=True): the child shares the caller's output.
func pushRun(ctx context.Context, argv []string, dir string, env []string, stdout, stderr io.Writer) error {
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...) //nolint:gosec // the exporter and compiler the project names
	cmd.Dir, cmd.Env, cmd.Stdout, cmd.Stderr = dir, env, stdout, stderr
	cmd.WaitDelay = 5 * time.Second
	if err := cmd.Run(); err != nil {
		return pushRunErr(argv, err)
	}
	return nil
}

// pushOutput is subprocess.check_output: standard output is returned, standard error is the caller's.
func pushOutput(ctx context.Context, argv []string, dir string, timeout time.Duration, stderr io.Writer) (string, error) {
	if timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, timeout)
		defer cancel()
	}
	var out bytes.Buffer
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...) //nolint:gosec // fixed Xcode and Node probes
	cmd.Dir, cmd.Stdout, cmd.Stderr = dir, &out, stderr
	cmd.WaitDelay = 5 * time.Second
	if err := cmd.Run(); err != nil {
		if timeout > 0 && errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return "", &pushPyError{msg: fmt.Sprintf("Command '%s' timed out after %d seconds", pushPyListRepr(argv), int(timeout.Seconds())), err: err}
		}
		return "", pushRunErr(argv, err)
	}
	return out.String(), nil
}

func pushRunErr(argv []string, err error) error {
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		code := exit.ExitCode()
		if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			code = -int(status.Signal())
		}
		return &pushPyError{msg: fmt.Sprintf("Command '%s' returned non-zero exit status %d.", pushPyListRepr(argv), code), err: err}
	}
	return pushOsErr(err)
}
