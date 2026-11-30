package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/user"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/cli/waitfile"
	"frostline/render"
	"frostline/schema"
)

var errInternalUsage = errors.New("usage: frostline _dispatch -- ARGV")

func configuredKit() string {
	kit := "/opt/frostline"
	if data, err := os.ReadFile("/etc/frostline/home"); err == nil && strings.TrimSpace(string(data)) != "" {
		kit = filepath.Clean(strings.TrimSpace(string(data)))
	}
	executable, _ := os.Executable()
	return kitForExecutable(kit, executable)
}

func kitForExecutable(active, executable string) string {
	const front = "/libexec/frostline-client/frostline-linux-arm64"
	if kit, found := strings.CutSuffix(executable, front); found && (kit == active || filepath.Dir(kit) == active+"-kits") {
		return kit
	}
	return active
}

func serviceUser() bool {
	record, err := os.ReadFile("/etc/frostline/user")
	if err != nil {
		return false
	}
	account, err := user.Lookup(strings.TrimSpace(string(record)))
	return err == nil && account != nil && account.Uid == strconv.Itoa(os.Getuid())
}

func installedWrapper() string {
	data, _ := os.ReadFile("/etc/frostline/wrapper")
	return wrapperPath(string(data))
}

func wrapperPath(record string) string {
	if strings.TrimSpace(record) == "/usr/local/sbin/frostline" {
		return "/usr/local/sbin/frostline"
	}
	return "/usr/local/bin/frostline"
}

func kitEnvironment(kit string) []string {
	env := replaceEnv(os.Environ(), "FROSTLINE_HOME", kit)
	if data, err := os.ReadFile("/etc/frostline/state"); err == nil {
		env = replaceEnv(env, "FROSTLINE_STATE", strings.TrimSpace(string(data)))
	}
	return replaceEnv(env, "FROSTLINE_WRAPPER", installedWrapper())
}

func executeLegacyCaller(kit string, argv []string) int {
	if serviceUser() {
		return execute(filepath.Join(kit, "bin", "frostline"), argv, kitEnvironment(kit))
	}
	client := filepath.Join(kit, "stack", "tools", "frostline_client.py")
	return execute("/usr/bin/python3", append([]string{"-B", client}, argv...), kitEnvironment(kit))
}

func (app *frontend) routeCaller(ctx context.Context, kit string, raw, argv []string, device wire.DeviceID, jsonMode bool) (int, bool) {
	tokens, jsonMode := callerTokens(argv, jsonMode)
	if len(tokens) == 0 {
		return 0, false
	}
	if code, taken := waitfile.Run(ctx, tokens, jsonMode, app.stdout, app.stderr, nil, app.isService != nil && app.isService()); taken {
		return code, true // a file is looked at as the person who waits for it, never as the service user (a take's step)
	}
	if tokens[0] == "forward" && len(tokens) > 1 && tokens[1] == "agent" {
		return app.routeForward(kit, tokens, device)
	}
	if tokens[0] == "team" {
		return app.routeTeam(ctx, kit, tokens, jsonMode), true
	}
	if tokens[0] == "token" || tokens[0] == "serve" {
		if tokens[0] == "token" {
			// The box form of the token verbs (design §6): frostline token ls|create|revoke.
			tokens = append([]string{"serve"}, tokens...)
		}
		if device != "" && len(tokens) > 2 && tokens[1] == "token" && tokens[2] == "create" && namesDevice(raw) {
			// `token create --device D` pins the token: the front took the first --device as its own (which device a call
			// acts on) and a token pin is that word, so it goes back where the verb reads it. Only a --device the person typed pins
			// (FROSTLINE_DEVICE is a default for calls, not a pin: REVIEW-1712b S4).
			tokens = append(tokens, "--device", string(device))
		}
		if (app.uid != nil && app.uid() == 0) || (app.isService != nil && app.isService()) {
			return commandError("serve", jsonMode, render.ClientPermission, "serve requires a member or administrator account", "run frostline serve from your own account", 2), true
		}
		if !app.tokenListOnly(tokens) && restrictedOrigin(app.originLookup) {
			return commandError("serve", jsonMode, render.ClientPermission, "serve and token changes require a direct shell as your Unix account",
				"frostline token ls   (looking is allowed)", 2), true
		}
		return app.runServe(ctx, kit, tokens, jsonMode), true
	}
	if tokens[0] == "update" && app.updater != "" {
		if _, err := os.Stat(app.updater); err == nil {
			return app.exec("/usr/bin/python3", append([]string{"-B", app.updater}, raw...), kitEnvironment(kit)), true
		}
	}
	if app.isService != nil && app.isService() && !coreServes(tokens[0]) {
		// W4 removes the service-user Python route with the legacy adapter (issue 1408).
		return app.exec(filepath.Join(kit, "bin", "frostline"), raw, kitEnvironment(kit)), true
	}

	return 0, false
}

// coreServes reports whether the core answers verb with its own Go handler: it has no Python route.
func coreServes(verb string) bool {
	catalog, err := schema.Commands()
	return err == nil && catalog.Verbs[verb].Impl == "go"
}

// namesDevice reports whether the person typed a --device (or --device=D), not the front taking it from the environment.
func namesDevice(raw []string) bool {
	for _, word := range raw {
		if word == "--" {
			return false
		}
		if word == "--device" || strings.HasPrefix(word, "--device=") {
			return true
		}
	}
	return false
}

// tokenListOnly is `serve token ls`, the one serve command a gated origin (a forced-command key, an MCP or Code Mode child)
// may run: starting a serve and creating or revoking a credential need a direct shell (REVIEW-1684 finding 3).
func (app *frontend) tokenListOnly(tokens []string) bool {
	return len(tokens) == 3 && tokens[0] == "serve" && tokens[1] == "token" && tokens[2] == "ls"
}

// originLookup is the environment lookup that names the call's origin (tests fake it through getenv alone).
func (app *frontend) originLookup(key string) (string, bool) {
	if app.lookupEnv != nil {
		return app.lookupEnv(key)
	}
	v := app.getenv(key)
	return v, v != ""
}

func callerTokens(argv []string, jsonMode bool) ([]string, bool) {
	tokens := make([]string, 0, len(argv))
	for i, token := range argv {
		switch token {
		case "--":
			return append(tokens, argv[i:]...), jsonMode
		case "--json":
			jsonMode = true
		case "--verbose", "-v", "--quiet", "-q":
			continue
		default:
			tokens = append(tokens, token)
		}
	}
	return tokens, jsonMode
}

func flagValue(argv []string, flag string) string {
	for i, arg := range argv {
		if arg == "--" {
			break
		}
		key, value, inline := strings.Cut(arg, "=")
		if key != flag {
			continue
		}
		if inline {
			return value
		}
		if i+1 < len(argv) {
			return argv[i+1]
		}
	}
	return ""
}

func forwardMutation(argv []string) bool {
	if len(argv) > 0 && strings.HasPrefix(argv[0], "_forward-") { // the supervisor's own steps: never a restricted origin's
		return true
	}
	return len(argv) > 1 && argv[0] == "forward" && slices.Contains([]string{"add", "allow", "disallow", "rm", "agent"}, argv[1])
}

func (app *frontend) routeForward(kit string, argv []string, device wire.DeviceID) (int, bool) {
	if argv[1] != "agent" {
		return 0, false
	}
	helper := filepath.Join(kit, "stack", "tools", "frostline_mount.py")
	args := []string{"-n", "/usr/bin/python3", "-I", "-B", helper, "forward-run"}
	if device != "" {
		args = append(args, "--device", string(device))
	}
	return app.exec("/usr/bin/sudo", append(args, argv[2:]...), os.Environ()), true
}

func restrictedOrigin(lookup func(string) (string, bool)) bool {
	origin := callOrigin(lookup)
	return origin != wire.OriginCLI && origin != wire.OriginExtension
}

func callOrigin(lookup func(string) (string, bool)) wire.Origin {
	for _, source := range []struct {
		key    string
		origin wire.Origin
	}{
		{"SSH_ORIGINAL_COMMAND", wire.OriginSSHForced},
		{"FROSTLINE_SERVE_CHILD", wire.OriginServe},
		{"FROSTLINE_RUN_ID", wire.OriginCodeMode},
		{"FROSTLINE_MCP_RUN_AUTH", wire.OriginMCP},
		{"FROSTLINE_MCP_CHILD", wire.OriginMCP},
		{"FROSTLINE_JOURNAL_VIA", wire.OriginJournal},
		{"FROSTLINE_GATED", wire.OriginGated},
		{"FROSTLINE_EXTENSION_CHILD", wire.OriginExtension},
	} {
		if _, present := lookup(source.key); present {
			return source.origin
		}
	}
	return wire.OriginCLI
}

func execute(path string, args, env []string) int {
	return failure(syscall.Exec(path, append([]string{path}, args...), env)) // #nosec G204 -- explicit local caller commands
}

func replaceEnv(env []string, name, value string) []string {
	env = slices.DeleteFunc(env, func(entry string) bool { return strings.HasPrefix(entry, name+"=") })
	return append(env, name+"="+value)
}

func commandError(verb string, asJSON bool, kind render.ClientErrorKind, message, next string, code int) int {
	return writeCommandError(os.Stdout, os.Stderr, verb, asJSON, kind, message, next, code)
}

func writeCommandError(stdout, stderr io.Writer, verb string, asJSON bool, kind render.ClientErrorKind, message, next string, code int) int {
	if kind == render.ClientRemoved {
		_, _ = fmt.Fprintf(stderr, "removed: %s\n", message)
	} else {
		first, width := utf8.DecodeRuneInString(message)
		display := message
		if width > 0 {
			display = string(unicode.ToUpper(first)) + message[width:]
		}
		_, _ = fmt.Fprintf(stderr, "x %s\n  Next:  %s\n", display, next)
	}
	if asJSON {
		if err := json.NewEncoder(stdout).Encode(struct {
			Command string                 `json:"cmd"`
			Error   render.ClientErrorKind `json:"error"`
			Message string                 `json:"message"`
			Next    string                 `json:"next"`
			Exit    int                    `json:"exit"`
			OK      bool                   `json:"ok"`
		}{verb, kind, message, next, code, false}); err != nil {
			return writeFailure(stderr, err)
		}
	}
	return code
}

func extensionCommand(argv []string) (string, []string, wire.DeviceID, bool) {
	var device wire.DeviceID
	var jsonMode bool
	for i := 0; i < len(argv); i++ {
		token := argv[i]
		switch {
		case token == "--device" && i+1 < len(argv):
			i++
			device = wire.DeviceID(argv[i])
		case strings.HasPrefix(token, "--device="):
			device = wire.DeviceID(strings.TrimPrefix(token, "--device="))
		case token == "--json":
			jsonMode = true
		case token == "-v" || token == "--verbose" || token == "-q" || token == "--quiet":
			continue
		case extensionName(token):
			return token, argv[i:], device, jsonMode
		default:
			return "", nil, "", false
		}
	}
	return "", nil, "", false
}

func extensionName(name string) bool {
	return namedDevice(name, 32) && name[0] >= 'a' && name[0] <= 'z' && name == strings.ToLower(name)
}

func teamMember() bool {
	_, err := user.LookupGroup("frostline-users")
	return err == nil && !serviceUser()
}

// extensionCall is one public extension the front runs: its argv (name first), the device and output mode it gets,
// and whether the caller is a team member (shipped extensions only, under the member contract).
type extensionCall struct {
	kit    string
	device wire.DeviceID
	argv   []string
	json   bool
	member bool
}

func (app *frontend) runExtension(call *extensionCall) (int, bool) {
	if app.extension != nil {
		return app.extension(call)
	}
	return runExtension(call)
}

func (app *frontend) shipsExtension(kit, name string) bool {
	if app.shipped != nil {
		return app.shipped(kit, name)
	}
	return shippedExtension(kit, name)
}
