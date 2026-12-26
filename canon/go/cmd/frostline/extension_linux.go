package main

import (
	"os"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"frostline/adapters/extension"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/domain/nextstep"
	"frostline/render"
)

func runExtension(call *extensionCall) (int, bool) {
	name := call.argv[0]
	refuse := func(kind render.ClientErrorKind, message string, code int) (int, bool) {
		return writeCommandError(call.stdout, call.stderr, name, call.json, kind, message, nextstep.Frostline("help").Said(string(call.device)), code), true
	}
	if !namedDevice(name, 40) {
		return 0, false
	}
	path, fd, why := extension.Resolve(call.kit, name, extensionSearchPath(call.member, os.Getenv("PATH")))
	// A gated origin (Code Mode, MCP, serve) and root never run an extension: they are told so, never "no verb".
	if (fd != nil || why != "") && !extensionCallerAllowed(os.Getuid(), os.Geteuid(), call.lookup) {
		if fd != nil {
			_ = fd.Close()
		}
		message := "frostline " + name + " is an extension and runs only from a direct shell as your Unix account, not as root or through sudo"
		if marker := originMarker(call.lookup); marker != "" {
			message += "; this call is marked as another origin (" + marker + " is set)"
		}
		return refuse(render.ClientPermission, message, 2)
	}
	if fd == nil {
		if why == "" {
			return 0, false // nothing of that name anywhere: the CLI answers for an unknown verb
		}
		message := "frostline " + name + " was found and not run: " + why
		return refuse(render.ClientPermission, message, 126)
	}
	defer func() { _ = fd.Close() }()
	if problem := deviceProblem(call.device, name); problem != "" {
		return refuse(render.ClientUsage, problem, 2)
	}
	info, err := fd.Stat()
	if err != nil {
		return failure(err), true
	}
	pinned := "/proc/self/fd/" + strconv.FormatUint(uint64(fd.Fd()), 10)
	if modeErr := extension.CheckMode(pinned, info.Mode(), syscall.Getxattr); modeErr != nil {
		return failure(modeErr), true
	}
	env := extensionEnv(installedWrapper(), call.device, call.json)
	if call.member {
		if !extension.Trusted(memberWrapper) {
			return refuse(render.ClientPermission, "the installed Frostline wrapper is required ("+memberWrapper+")", 126)
		}
		env = memberEnvironment(env)
	}
	_, _, errno := syscall.Syscall(syscall.SYS_FCNTL, fd.Fd(), syscall.F_SETFD, 0)
	if errno != 0 {
		return failure(errno), true
	}
	err = syscall.Exec(pinned, append([]string{path}, call.argv[1:]...), env) // #nosec G204 -- execute pinned root-owned extension as caller
	return failure(err), true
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
	session, key := os.Getenv("FROSTLINE_SESSION"), callerio.KeyEnviron(os.Getenv)
	env := slices.DeleteFunc(os.Environ(), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return strings.HasPrefix(name, "FROSTLINE_")
	})
	env = append(append(env, key...), "FROSTLINE_BIN="+wrapper, "FROSTLINE_EXTENSION_CHILD=1")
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

// originMarker is the environment variable that marks this call as not a person's own shell ("" when none does).
func originMarker(lookup func(string) (string, bool)) string {
	for _, source := range originMarkers {
		if _, present := lookup(source.key); present {
			return source.key
		}
	}
	return ""
}
