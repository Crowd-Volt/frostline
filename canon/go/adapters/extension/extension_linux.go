// Package extension finds the `frostline-NAME` programs the front may run, the kit's own and the caller's, and says why one it
// found is not run. Every security decision about an extension's files is made here.
package extension

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unicode/utf8"

	"frostline/domain/observe"
)

var errUnsafeExtension = errors.New("extension has set-ID permissions or file capabilities")

// CheckMode refuses an executable with set-ID bits or file capabilities.
func CheckMode(pinned string, mode os.FileMode, getxattr func(string, string, []byte) (int, error)) error {
	if mode&(os.ModeSetuid|os.ModeSetgid) != 0 {
		return errUnsafeExtension
	}
	_, err := getxattr(pinned, "security.capability", nil)
	if err == nil {
		return errUnsafeExtension
	}
	if errors.Is(err, syscall.ENODATA) || errors.Is(err, syscall.ENOTSUP) {
		return nil
	}
	return err
}

// Resolve is the extension to run for NAME (an executable frostline-NAME): the kit's own, else the first acceptable one on path,
// pinned open. With none to run, why says what was found and why it was refused ("" when there is nothing of that name).
func Resolve(kit, name, path string) (resolved string, file *os.File, why string) {
	if Reserved(name) {
		return "", nil, ""
	}
	filename := "frostline-" + name
	shipped := filepath.Join(kit, "libexec", "frostline", filename)
	if _, err := os.Lstat(shipped); !errors.Is(err, os.ErrNotExist) { // the kit's own name is never taken from PATH
		if file, why = acceptExtension(shipped, filepath.Dir(shipped), name, true); file == nil {
			return "", nil, why
		}
		return shipped, file, ""
	}
	cwd, err := os.Getwd()
	if err != nil {
		return "", nil, ""
	}
	refuse := func(reason string) {
		if why == "" {
			why = reason // the first one found is the one the shell would have run
		}
	}
	for _, directory := range filepath.SplitList(path) {
		if !filepath.IsAbs(directory) {
			continue
		}
		candidate, resolveErr := filepath.EvalSymlinks(filepath.Join(directory, filename))
		if resolveErr != nil {
			continue
		}
		if specialExtensionPath(directory) || specialExtensionPath(candidate) {
			refuse(candidate + " is inside a .frostline folder, which a project can write: install it elsewhere on PATH")
			continue
		}
		// A project must not plant what runs through a PATH entry that points into it. "/" holds every file and is no project.
		if rel, relErr := filepath.Rel(cwd, candidate); cwd != "/" && (relErr != nil || filepath.IsLocal(rel)) {
			refuse(candidate + " is inside the current folder " + cwd + ", which a project there could have planted: run it from another folder")
			continue
		}
		accepted, reason := acceptExtension(candidate, directory, name, false)
		if accepted != nil {
			return candidate, accepted, ""
		}
		refuse(reason)
	}
	return "", nil, why
}

// acceptExtension opens the executable at path when it and its manifest in directory pass every check, else says which did not.
func acceptExtension(path, directory, name string, shipped bool) (*os.File, string) {
	file := openExtension(path, shipped, true)
	if file == nil {
		if shipped {
			return nil, path + " must be an executable file, root-owned in root-owned folders that no group or other account can write, " +
				"with no link, set-ID bit or file capability: install the kit again"
		}
		return nil, path + " is not a plain file you can execute, or it carries a set-ID bit or file capability"
	}
	if publicExtension(directory, name, shipped) {
		return file, ""
	}
	_ = file.Close()
	return nil, manifestProblem(filepath.Join(directory, name+".ext.json"), shipped)
}

// manifestProblem says why publicExtension refused the manifest. It only words the refusal: publicExtension decides.
func manifestProblem(manifest string, shipped bool) string {
	info, err := os.Lstat(manifest)
	switch {
	case errors.Is(err, os.ErrNotExist):
		return "it has no manifest " + manifest + `: write {"public": true} there, mode 0644`
	case err != nil || !info.Mode().IsRegular():
		return "its manifest " + manifest + " is a link or not a plain file"
	case info.Mode().Perm()&0o022 != 0:
		return fmt.Sprintf("its manifest %s is writable by its group or by everyone (mode %04o), so another account could change what it "+
			"allows: chmod 0644 %s", manifest, info.Mode().Perm(), observe.ShellQuote(manifest))
	}
	if file := openExtension(manifest, shipped, false); file != nil {
		_ = file.Close()
		return "its manifest " + manifest + ` must be one JSON object with "public": true`
	}
	if shipped {
		return "its manifest " + manifest + " must be root-owned in root-owned folders that no group or other account can write: install the kit again"
	}
	return "its manifest " + manifest + " belongs to another account, or its folder is reached through a link: put a folder of your own on PATH"
}

func specialExtensionPath(path string) bool {
	return slices.Contains(strings.Split(path, "/"), ".frostline")
}

func openExtension(path string, shipped, executable bool) *os.File {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return nil
	}
	const dirFlags = syscall.O_RDONLY | syscall.O_DIRECTORY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	dir, err := syscall.Open("/", dirFlags, 0)
	if err != nil {
		return nil
	}
	defer func() { _ = syscall.Close(dir) }()
	for part := range strings.SplitSeq(strings.TrimPrefix(filepath.Dir(path), "/"), "/") {
		if shipped && !trustedExtensionComponent(dir) {
			return nil
		}
		if part == "" {
			continue
		}
		child, openErr := syscall.Openat(dir, part, dirFlags, 0)
		if openErr != nil {
			return nil
		}
		_ = syscall.Close(dir)
		dir = child
	}
	if shipped && !trustedExtensionComponent(dir) {
		return nil
	}
	fd, err := syscall.Openat(dir, filepath.Base(path), syscall.O_RDONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil
	}
	file := os.NewFile(uintptr(fd), path)
	info, err := file.Stat()
	if err == nil && info != nil && info.Mode().IsRegular() &&
		(!shipped || trustedExtensionComponent(fd)) {
		if !executable {
			stat, ok := info.Sys().(*syscall.Stat_t)
			if ok && stat != nil && (stat.Uid == 0 || int64(stat.Uid) == int64(os.Geteuid())) && info.Mode().Perm()&0o022 == 0 {
				return file
			}
			_ = file.Close()
			return nil
		}
		pinned := "/proc/self/fd/" + strconv.Itoa(fd)
		if syscall.Access(pinned, 1) == nil && CheckMode(pinned, info.Mode(), syscall.Getxattr) == nil {
			return file
		}
	}
	_ = file.Close()
	return nil
}

// Trusted says whether path is an executable the kit's own trust rules accept: root-owned in root-owned folders.
func Trusted(path string) bool {
	file := openExtension(path, true, true)
	if file == nil {
		return false
	}
	_ = file.Close()
	return true
}

// trustedExtensionComponent says whether a directory or file of a shipped extension is root-owned and not group- or
// world-writable. A variable so a test can stand a temporary kit in for /opt.
var trustedExtensionComponent = rootOwnedComponent //nolint:gochecknoglobals // a test stands a temporary kit in for /opt

func rootOwnedComponent(fd int) bool {
	var stat syscall.Stat_t
	return syscall.Fstat(fd, &stat) == nil && stat.Uid == 0 && stat.Mode&0o022 == 0
}

func publicExtension(directory, name string, shipped bool) bool {
	const maxManifestBytes = 4096
	manifest := openExtension(filepath.Join(directory, name+".ext.json"), shipped, false)
	if manifest == nil {
		return false
	}
	defer func() { _ = manifest.Close() }()
	data, err := io.ReadAll(io.LimitReader(manifest, maxManifestBytes+1))
	if err != nil || len(data) > maxManifestBytes || !utf8.Valid(data) {
		return false
	}
	return extensionManifestPublic(data)
}

func extensionManifestPublic(data []byte) bool {
	decoder := json.NewDecoder(bytes.NewReader(data))
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') {
		return false
	}
	public := false
	seenPublic := false
	for decoder.More() {
		key, keyErr := decoder.Token()
		if keyErr != nil {
			return false
		}
		var value json.RawMessage
		if decoder.Decode(&value) != nil {
			return false
		}
		switch key {
		case "public":
			if seenPublic || json.Unmarshal(value, &public) != nil {
				return false
			}
			seenPublic = true
		case "description", "example":
			if len(value) == 0 || value[0] != '"' {
				return false
			}
		}
	}
	end, err := decoder.Token()
	if err != nil || end != json.Delim('}') {
		return false
	}
	_, err = decoder.Token()
	return public && errors.Is(err, io.EOF)
}

// Shipped is the kit's public extensions in name order, each held to the checks Resolve makes before it runs one, with the
// description its manifest gives (printable characters only).
func Shipped(kit string) []Listed {
	directory := filepath.Join(kit, "libexec", "frostline")
	manifests, err := filepath.Glob(filepath.Join(directory, "*.ext.json"))
	if err != nil {
		return nil
	}
	var listed []Listed
	for _, manifest := range manifests {
		name := strings.TrimSuffix(filepath.Base(manifest), ".ext.json")
		if name == "" || Reserved(name) || strings.Trim(name, "abcdefghijklmnopqrstuvwxyz0123456789-") != "" {
			continue
		}
		file, why := acceptExtension(filepath.Join(directory, "frostline-"+name), directory, name, true)
		if file == nil || why != "" {
			continue
		}
		_ = file.Close()
		listed = append(listed, Listed{Name: name, Description: manifestDescription(manifest)})
	}
	return listed
}

func manifestDescription(manifest string) string {
	file := openExtension(manifest, true, false)
	if file == nil {
		return ""
	}
	defer func() { _ = file.Close() }()
	var fields map[string]json.RawMessage
	var description string
	if json.NewDecoder(io.LimitReader(file, 4096)).Decode(&fields) != nil || json.Unmarshal(fields["description"], &description) != nil {
		return ""
	}
	return strings.Join(strings.FieldsFunc(description, func(r rune) bool { return !strconv.IsPrint(r) || r == ' ' }), " ")
}
