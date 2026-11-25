package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/render"
)

func runExtension(call *extensionCall) (int, bool) {
	name := call.argv[0]
	if !extensionCallerAllowed(os.Getuid(), os.Geteuid(), os.LookupEnv) || !namedDevice(name, 40) {
		return 0, false
	}
	path, fd := resolveExtension(call.kit, "frostline-"+name, extensionSearchPath(call.member, os.Getenv("PATH")))
	if fd == nil {
		return 0, false
	}
	defer func() { _ = fd.Close() }()
	if problem := deviceProblem(call.device, name); problem != "" {
		return commandError(name, call.json, render.ClientUsage, problem, "frostline help", 2), true
	}
	info, err := fd.Stat()
	if err != nil {
		return failure(err), true
	}
	pinned := "/proc/self/fd/" + strconv.FormatUint(uint64(fd.Fd()), 10)
	if modeErr := checkExtensionMode(pinned, info.Mode(), syscall.Getxattr); modeErr != nil {
		return failure(modeErr), true
	}
	env := extensionEnv(installedWrapper(), call.device, call.json)
	if call.member {
		wrapper := openExtension(memberWrapper, true, true)
		if wrapper == nil {
			return commandError(name, call.json, render.ClientPermission, "the installed Frostline wrapper is required ("+memberWrapper+")", "frostline help", 126), true
		}
		_ = wrapper.Close()
		env = memberEnvironment(env)
	}
	_, _, errno := syscall.Syscall(syscall.SYS_FCNTL, fd.Fd(), syscall.F_SETFD, 0)
	if errno != 0 {
		return failure(errno), true
	}
	err = syscall.Exec(pinned, append([]string{path}, call.argv[1:]...), env) // #nosec G204 -- execute pinned root-owned extension as caller
	return failure(err), true
}

// shippedExtension says whether the kit ships NAME as a public extension (libexec/frostline/frostline-NAME and its manifest).
func shippedExtension(kit, name string) bool {
	if !namedDevice(name, 40) {
		return false
	}
	_, file := resolveExtension(kit, "frostline-"+name, "")
	if file == nil {
		return false
	}
	_ = file.Close()
	return true
}

// memberWrapper is the wrapper a team member's extension calls back through (frostline_ext.exec_extension restricted).
const memberWrapper = "/usr/local/bin/frostline"

// extensionSearchPath is where an extension may come from besides the kit: a team member gets the kit's shipped
// extensions only, so no PATH.
func extensionSearchPath(member bool, path string) string {
	if member {
		return ""
	}
	return path
}

// memberEnvironment is the environment of a team member's extension: the caller's, without loader and interpreter
// hooks, with a fixed PATH and the installed wrapper as FROSTLINE_BIN.
func memberEnvironment(env []string) []string {
	env = slices.DeleteFunc(env, func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return strings.HasPrefix(name, "LD_") || strings.HasPrefix(name, "PYTHON") || name == "ENV" || name == "BASH_ENV" ||
			name == "PATH" || name == "FROSTLINE_BIN"
	})
	return append(env, "PATH=/usr/bin:/bin", "FROSTLINE_BIN="+memberWrapper)
}

func extensionCallerAllowed(uid, effectiveUID int, lookup func(string) (string, bool)) bool {
	return uid != 0 && uid == effectiveUID && !restrictedOrigin(lookup)
}

func extensionEnv(wrapper string, device wire.DeviceID, jsonMode bool) []string {
	session := os.Getenv("FROSTLINE_SESSION")
	env := slices.DeleteFunc(os.Environ(), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return strings.HasPrefix(name, "FROSTLINE_")
	})
	env = append(env, "FROSTLINE_BIN="+wrapper, "FROSTLINE_EXTENSION_CHILD=1")
	if device != "" {
		env = append(env, "FROSTLINE_DEVICE="+string(device))
	}
	if session != "" {
		env = append(env, "FROSTLINE_SESSION="+session)
	}
	if jsonMode {
		env = append(env, "FROSTLINE_JSON=1")
	}
	return env
}

var errUnsafeExtension = errors.New("extension has set-ID permissions or file capabilities")

func checkExtensionMode(pinned string, mode os.FileMode, getxattr func(string, string, []byte) (int, error)) error {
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

func resolveExtension(kit, filename, path string) (string, *os.File) {
	name := strings.TrimPrefix(filename, "frostline-")
	if reservedExtension(name) {
		return "", nil
	}
	shipped := filepath.Join(kit, "libexec", "frostline", filename)
	if file := openExtension(shipped, true, true); file != nil {
		if publicExtension(filepath.Dir(shipped), name, true) {
			return shipped, file
		}
		_ = file.Close()
	}
	if _, err := os.Lstat(shipped); !errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	cwd, err := os.Getwd()
	if err != nil {
		return "", nil
	}
	for _, directory := range filepath.SplitList(path) {
		if !filepath.IsAbs(directory) || specialExtensionPath(directory) {
			continue
		}
		candidate, resolveErr := filepath.EvalSymlinks(filepath.Join(directory, filename))
		if resolveErr != nil || specialExtensionPath(candidate) {
			continue
		}
		if rel, relErr := filepath.Rel(cwd, candidate); relErr != nil || filepath.IsLocal(rel) {
			continue
		}
		if file := openExtension(candidate, false, true); file != nil {
			if publicExtension(directory, name, false) {
				return candidate, file
			}
			_ = file.Close()
		}
	}
	return "", nil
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
		if syscall.Access(pinned, 1) == nil && checkExtensionMode(pinned, info.Mode(), syscall.Getxattr) == nil {
			return file
		}
	}
	_ = file.Close()
	return nil
}

// trustedExtensionComponent says whether a directory or file of a shipped extension is root-owned and not group- or
// world-writable. A variable so a test can stand a temporary kit in for /opt.
var trustedExtensionComponent = rootOwnedComponent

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
		case "replaces":
			if len(value) == 0 || value[0] != '{' {
				return false
			}
			var replacements map[string]json.RawMessage
			if json.Unmarshal(value, &replacements) != nil {
				return false
			}
			for _, replacement := range replacements {
				if len(replacement) == 0 || replacement[0] != '"' {
					return false
				}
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
