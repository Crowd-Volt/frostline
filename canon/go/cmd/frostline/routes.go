package main

import (
	"cmp"
	"context"
	"errors"
	"io"
	"os"
	"slices"
	"strings"
	"syscall"

	"frostline/api/wire"
	"frostline/cli/coderun"
	"frostline/cli/local"
	"frostline/cli/refusal"
	"frostline/cli/remote"
	"frostline/cli/servebox"
	"frostline/cli/team"
	"frostline/cli/waitfile"
	"frostline/domain/nextstep"
	"frostline/internal/kithome"
	"frostline/render"
)

var errInternalUsage = errors.New("usage: frostline _dispatch -- ARGV")

// configuredKit is the kit this front belongs to (kithome.Dir).
func configuredKit() string {
	executable, _ := os.Executable()
	return kithome.Dir(executable, kithome.File)
}

// installedWrapper is the front the installer puts on PATH.
func installedWrapper() string { return "/usr/local/bin/frostline" }

func kitEnvironment(kit string) []string {
	env := replaceEnv(os.Environ(), "FROSTLINE_HOME", kit)
	env = replaceEnv(env, "FROSTLINE_STATE", local.StateDir())
	return replaceEnv(env, "FROSTLINE_WRAPPER", installedWrapper())
}

// executeLegacyCaller runs a verb the core does not serve through the kit's Python client, as this account.
func executeLegacyCaller(kit string, argv []string) int {
	path, args, env := local.InNamespace(kit, argv, os.Environ())
	return execute(path, args, env)
}

func (app *frontend) routeCaller(ctx context.Context, kit string, raw, argv []string, device wire.DeviceID, jsonMode bool) (int, bool) {
	tokens, jsonMode := callerTokens(argv, jsonMode)
	if len(tokens) == 0 {
		return 0, false
	}
	if code, taken := waitfile.Run(ctx, tokens, jsonMode, app.stdout, app.stderr, nil, false); taken {
		return code, true
	}
	if tokens[0] == "team" {
		return app.routeTeam(ctx, tokens, jsonMode), true
	}
	if tokens[0] == "token" || tokens[0] == "serve" {
		// `token create|ls|revoke` is the one path of the token verbs; `serve token` is a removed name the refusal answers.
		if device != "" && tokens[0] == "token" && len(tokens) > 1 && tokens[1] == "create" && namesDevice(raw) {
			// `token create --device D` pins the token: the front took the first --device as its own (which device a call
			// acts on) and a token pin is that word, so it goes back where the verb reads it. Only a --device the person typed pins
			// (FROSTLINE_DEVICE is a default for calls, not a pin: REVIEW-1712b S4).
			tokens = append(tokens, "--device", string(device))
		}
		if app.uid != nil && app.uid() == 0 {
			return app.refuseServe(jsonMode, render.ClientPermission, "serve runs as your own account, not as root",
				nextstep.Words("run it from your own account")), true
		}
		if !app.tokenListOnly(tokens) && restrictedOrigin(app.originLookup) {
			return app.refuseServe(jsonMode, render.ClientPermission, "serve and token changes require a direct shell as your Unix account",
				nextstep.Frostline("token", "ls").Hint("looking is allowed")), true
		}
		return app.runServe(ctx, kit, tokens, jsonMode), true
	}
	if tokens[0] == "run" && !coderun.Other(tokens[1:]) && !helpRequested(tokens[1:]) {
		return app.codeRun(ctx, kit, tokens[1:], device, jsonMode), true
	}
	if tokens[0] == "update" && app.updater != "" {
		if _, err := os.Stat(app.updater); err == nil {
			return app.exec("/usr/bin/python3", append([]string{"-B", app.updater}, raw...), kitEnvironment(kit)), true
		}
	}
	return 0, false
}

// namesDevice reports whether the person typed a --device (or --device=D), not the front taking it from the env.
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

// tokenListOnly is `token ls`, the one serve command a gated origin (a forced-command key, an MCP or Code Mode child)
// may run: starting a serve and creating or revoking a credential need a direct shell (REVIEW-1684 finding 3).
func (app *frontend) tokenListOnly(tokens []string) bool {
	return len(tokens) == 2 && tokens[0] == "token" && tokens[1] == "ls"
}

// routeTeam is cli/team.
func (app *frontend) routeTeam(ctx context.Context, tokens []string, jsonMode bool) int {
	env := team.Env{Out: app.stdout, Err: app.stderr, Asker: app.arbiter, Interfaces: servebox.SystemInterfaces, Admin: &app.admin, Euid: app.euid(),
		Origin: callOrigin(app.originLookup), Owner: &team.Owner{Socket: app.client.Socket, Home: app.getenv("HOME")},
		Fail: func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
			return app.refuse(tokens[0], jsonMode, kind, message, next, code)
		}}
	return team.Route(ctx, &env, tokens, jsonMode)
}

func (app *frontend) euid() int {
	if app.uid != nil {
		return app.uid()
	}
	return os.Geteuid()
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

func forwardMutation(argv []string) bool {
	if len(argv) > 0 && strings.HasPrefix(argv[0], "_forward-") { // the supervisor's own steps: never a restricted origin's
		return true
	}
	return len(argv) > 2 && argv[0] == "net" && argv[1] == "forward" && !slices.Contains(argv[2:], "--help") && !slices.Contains(argv[2:], "-h")
}

func restrictedOrigin(lookup func(string) (string, bool)) bool {
	origin := callOrigin(lookup)
	return origin != wire.OriginCLI && origin != wire.OriginExtension
}

// originMarkers, in precedence order.
var originMarkers = []struct {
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
}

func callOrigin(lookup func(string) (string, bool)) wire.Origin {
	for _, source := range originMarkers {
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

func (app *frontend) refuseServe(asJSON bool, kind render.ClientErrorKind, message string, next nextstep.Step) int {
	return app.refuse("serve", asJSON, kind, message, next, 2)
}

// namingContext is the front's stdout and stderr, with the context that the call named in the commands of its answers, the box's too. off is for a
// call that no context has.
func (app *frontend) namingContext(named string, off bool) (io.Writer, io.Writer) {
	name := cmp.Or(named, app.getenv("FROSTLINE_CONTEXT"))
	if off || name == "" {
		return app.stdout, app.stderr
	}
	return remote.NewStepWriter(app.stdout, name), remote.NewStepWriter(app.stderr, name)
}

// refuse prints a refusal of this call and its next step, for the phone the call named. It returns code.
func (app *frontend) refuse(verb string, asJSON bool, kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
	return writeCommandError(app.stdout, app.stderr, verb, asJSON, kind, message, next.Said(app.device), code)
}

func writeCommandError(stdout, stderr io.Writer, verb string, asJSON bool, kind render.ClientErrorKind, message string, next nextstep.Said, code int) int {
	answer := refusal.Answer{Verb: verb, Kind: kind, Message: message, Said: next, Exit: code}
	if err := answer.Write(stdout, stderr, asJSON); err != nil {
		return writeFailure(stderr, err)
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

// extensionCall is one public extension the front runs: its argv (name first), the device and output mode it gets,
// and whether the caller is a member (shipped only).
type extensionCall struct {
	lookup         func(string) (string, bool)
	stdout, stderr io.Writer
	kit            string
	device         wire.DeviceID
	argv           []string
	json           bool
	member         bool
}

func (app *frontend) runExtension(call *extensionCall) (int, bool) {
	if app.extension != nil {
		return app.extension(call)
	}
	return runExtension(call)
}
