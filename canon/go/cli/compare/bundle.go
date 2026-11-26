package compare

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
)

const (
	maxBundleFiles = 50000
	maxBundleBytes = 2 << 30
	maxBundleDepth = 64
)

// anchor makes raw an absolute path under cwd, refusing the forms the verbs refuse: empty, NUL, a leading dash, "..".
func anchor(raw, flag, cwd string) (string, *Error) {
	if raw == "" || strings.ContainsRune(raw, 0) || strings.HasPrefix(raw, "-") {
		return "", usage("%s must be a valid path", flag)
	}
	cleaned := strings.TrimRight(raw, "/")
	if cleaned == "" {
		cleaned = "/"
	}
	if cleaned == "~" || strings.HasPrefix(cleaned, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			cleaned = filepath.Join(home, strings.TrimPrefix(cleaned, "~"))
		}
	}
	for _, part := range strings.Split(cleaned, "/") {
		if part == ".." {
			return "", usage("%s must not contain .. (%s)", flag, raw)
		}
	}
	if filepath.IsAbs(cleaned) {
		return filepath.Clean(cleaned), nil
	}
	return filepath.Join(cwd, cleaned), nil
}

// noLinks refuses a path with a symbolic link in any of its components.
func noLinks(target, flag string) *Error {
	current := "/"
	for _, part := range strings.Split(strings.TrimPrefix(target, "/"), "/") {
		current = filepath.Join(current, part)
		info, err := os.Lstat(current)
		switch {
		case err != nil:
			return usage("%s cannot be accessed (%s): %v", flag, target, reason(err))
		case info.Mode()&os.ModeSymlink != 0:
			return usage("%s must be a physical path without symbolic links: %s", flag, target)
		}
	}
	return nil
}

// reason is the part of an I/O error a person reads: "no such file or directory", without the operation and path.
func reason(err error) error {
	var pathErr *fs.PathError
	if errors.As(err, &pathErr) {
		return pathErr.Err
	}
	return err
}

// Bundle is a validated .app bundle and its content fingerprint (the first 16 hex digits of a hash of its tree).
type Bundle struct {
	Path        string
	Fingerprint string
}

// ValidateBundle walks a simulator .app bundle without following links and fingerprints its content: it is a directory with a
// regular Info.plist; no link leaves it; no special file is in it; it stays inside the entry, byte and depth limits. The bytes
// the verbs upload are read again by `up --app`; this walk is what refuses a bad bundle before any pass starts.
func ValidateBundle(raw, flag, cwd string) (Bundle, *Error) {
	target, problem := anchor(raw, flag, cwd)
	if problem != nil {
		return Bundle{}, problem
	}
	name := filepath.Base(target)
	if !strings.HasSuffix(name, ".app") || len(name) <= 4 {
		return Bundle{}, usage("%s must be a .app bundle directory (got %s)", flag, raw)
	}
	if problem := noLinks(target, flag); problem != nil {
		return Bundle{}, problem
	}
	root, err := os.OpenRoot(target)
	if err != nil {
		return Bundle{}, usage("%s must be a .app bundle directory (not a file): %s", flag, raw)
	}
	defer func() { _ = root.Close() }()
	plist, err := root.Lstat("Info.plist")
	switch {
	case err != nil:
		return Bundle{}, usage("%s is not a valid .app bundle (missing Info.plist): %s", flag, raw)
	case plist.Mode()&os.ModeSymlink != 0:
		return Bundle{}, usage("%s Info.plist must be a regular file, not a symbolic link: %s", flag, raw)
	case !plist.Mode().IsRegular():
		return Bundle{}, usage("%s Info.plist must be a regular file: %s", flag, raw)
	}
	h := sha256.New()
	entries, size := 0, int64(0)
	var walk func(dir string, depth int) *Error
	walk = func(dir string, depth int) *Error {
		if depth > maxBundleDepth {
			return usage("%s exceeds maximum directory depth (%d)", flag, maxBundleDepth)
		}
		list, err := fs.ReadDir(root.FS(), dir)
		if err != nil {
			return usage("%s cannot read %s: %v", flag, dir, reason(err))
		}
		sort.Slice(list, func(i, j int) bool { return list[i].Name() < list[j].Name() })
		for _, entry := range list {
			entries++
			if entries > maxBundleFiles {
				return usage("%s exceeds the %d entry limit for a .app bundle", flag, maxBundleFiles)
			}
			rel := entry.Name()
			if dir != "." {
				rel = path.Join(dir, entry.Name())
			}
			info, err := root.Lstat(rel)
			if err != nil {
				return usage("%s cannot read %s: %v", flag, rel, reason(err))
			}
			switch mode := info.Mode(); {
			case mode&os.ModeSymlink != 0:
				link, err := root.Readlink(rel)
				if err != nil {
					return usage("%s cannot read link %s: %v", flag, rel, reason(err))
				}
				resolved := path.Clean(path.Join(path.Dir(rel), link))
				if path.IsAbs(link) || resolved == ".." || strings.HasPrefix(resolved, "../") {
					return usage("%s contains a symbolic link escaping the .app bundle: %s -> %s", flag, rel, link)
				}
				// the lexical check above cannot see a link that goes through another one (d -> ., then l -> d/../x); the pinned root
				// follows links the way the system does and refuses a path that leaves it
				if _, err := root.Stat(rel); err != nil && !errors.Is(err, fs.ErrNotExist) {
					return usage("%s contains a symbolic link escaping the .app bundle: %s -> %s", flag, rel, link)
				}
				_, _ = fmt.Fprintf(h, "L %s -> %s\n", rel, link)
			case mode.IsDir():
				_, _ = fmt.Fprintf(h, "D %s\n", rel)
				if problem := walk(rel, depth+1); problem != nil {
					return problem
				}
			case mode.IsRegular():
				digest, n, err := hashFile(root, rel, &size)
				if errors.Is(err, errBundleTooBig) {
					return usage("%s exceeds the %d MiB bundle size limit", flag, maxBundleBytes>>20)
				}
				if err != nil {
					return usage("%s cannot read %s: %v", flag, rel, reason(err))
				}
				if after, err := root.Lstat(rel); err != nil || after.Size() != info.Size() || !after.ModTime().Equal(info.ModTime()) {
					return usage("%s changed while reading %s", flag, rel)
				}
				_, _ = fmt.Fprintf(h, "F %s %d %s\n", rel, n, digest)
			default:
				return usage("%s contains a special file: %s", flag, rel)
			}
		}
		return nil
	}
	if problem := walk(".", 0); problem != nil {
		return Bundle{}, problem
	}
	return Bundle{Path: target, Fingerprint: hex.EncodeToString(h.Sum(nil))[:16]}, nil
}

var errBundleTooBig = errors.New("bundle too big")

func hashFile(root *os.Root, rel string, total *int64) (string, int64, error) {
	file, err := root.Open(rel)
	if err != nil {
		return "", 0, err
	}
	defer func() { _ = file.Close() }()
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(file, maxBundleBytes+1-*total))
	*total += n
	if *total > maxBundleBytes {
		return "", n, errBundleTooBig
	}
	return hex.EncodeToString(h.Sum(nil)), n, err
}
