package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"regexp"
	"strconv"
	"strings"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/lforward"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/cli/session"
	"frostline/render"
	"frostline/schema"
)

// remoteCaller sends one call to a member's serve; remote.Caller is the production one.
type remoteCaller interface {
	Call(ctx context.Context, call *wire.Call, t *callerio.Transfer, streams local.Streams, interrupts <-chan os.Signal, artifacts local.ArtifactSink) (wire.Exit, error)
}

const contextsRefused = "contexts are for your own account: root and the service user never use them"

const (
	loginUsage   = "frostline login INVITE [--address HOST:PORT] [--name NAME] [--default-device DEVICE] [--set-origin]   |   frostline login URL --pin PIN [--core-key FP] [--name NAME] [--default-device DEVICE] [--token-file FILE]"
	contextUsage = "frostline context ls | use NAME | rm NAME"
	maxTokenRead = 4097
)

// takeContext removes the global --context NAME (or --context=NAME) from the flags that come before the verb. A --context
// after the verb is the verb's own: `type --context=one` types that text. It stops at "--".
func takeContext(argv []string) ([]string, string, bool) {
	for i := 0; i < len(argv); i++ {
		token := argv[i]
		switch {
		case token == "--":
			return argv, "", true
		case token == "--context" && i+1 < len(argv):
			return append(append([]string{}, argv[:i]...), argv[i+2:]...), argv[i+1], true
		case strings.HasPrefix(token, "--context="):
			return append(append([]string{}, argv[:i]...), argv[i+1:]...), strings.TrimPrefix(token, "--context="), true
		case token == "--context":
			return argv, "", false // a --context with no name
		case token == "--device" || token == "--session":
			i++ // a front flag with its value
		case strings.HasPrefix(token, "-"):
			// another front flag (--solo, --json, --verbose, --device=X): the verb has not started
		default:
			return argv, "", true // the verb: everything after it belongs to the verb
		}
	}
	return argv, "", true
}

// contextsAllowed reports whether this identity may use remote contexts. Root and the service user never do: HTTPS and
// tokens never run as the service uid (ruling 5), and every service-uid process may be a device tree's (ruling 2), which
// could plant a context under the service user's home. Neither identity opens a context store.
func (app *frontend) contextsAllowed() bool {
	return (app.uid == nil || app.uid() != 0) && (app.isService == nil || !app.isService())
}

func (app *frontend) configDir() (string, error) {
	if app.confDir != nil {
		return app.confDir()
	}
	return remote.ConfigDir(app.getenv)
}

func (app *frontend) build() (https.Build, error) {
	if app.selfBuild != nil {
		return app.selfBuild()
	}
	return remote.SelfBuild()
}

func (app *frontend) openStore(create bool) (*remote.Store, error) {
	dir, err := app.configDir()
	if err != nil {
		return nil, err
	}
	return remote.OpenStore(dir, create)
}

// routeContexts answers `login` and `context`, which belong to the laptop front and never reach a box.
func (app *frontend) routeContexts(ctx context.Context, tokens []string, jsonMode bool) (int, bool) {
	if len(tokens) == 0 || (tokens[0] != "login" && tokens[0] != "context") {
		return 0, false
	}
	usage := loginUsage
	if tokens[0] == "context" {
		usage = contextUsage
	}
	fail := func(kind render.ClientErrorKind, message, next string) (int, bool) {
		return writeCommandError(app.stdout, app.stderr, tokens[0], jsonMode, kind, message, next, 2), true
	}
	if helpRequested(tokens[1:]) {
		_, _ = fmt.Fprintln(app.stdout, "usage: "+usage)
		return 0, true
	}
	if !app.contextsAllowed() {
		return fail(render.ClientPermission, contextsRefused, usage)
	}
	if tokens[0] == "login" {
		return app.login(ctx, tokens[1:], jsonMode, fail)
	}
	return app.contextVerb(tokens[1:], jsonMode, fail)
}

type failFn = func(render.ClientErrorKind, string, string) (int, bool)

type loginOptions struct {
	url, pin, name, device, tokenFile, core string
}

func parseLogin(args []string) (loginOptions, string) {
	var o loginOptions
	for i := 0; i < len(args); i++ {
		flag, value, inline := strings.Cut(args[i], "=")
		take := func() (string, bool) {
			if inline {
				return value, true
			}
			if i+1 < len(args) {
				i++
				return args[i], true
			}
			return "", false
		}
		var ok bool
		switch flag {
		case "--pin":
			o.pin, ok = take()
		case "--name":
			o.name, ok = take()
		case "--default-device":
			o.device, ok = take()
		case "--token-file":
			o.tokenFile, ok = take()
		case "--core-key":
			o.core, ok = take()
		default:
			if strings.HasPrefix(args[i], "-") || o.url != "" {
				return o, "unexpected argument " + args[i]
			}
			o.url, ok = args[i], true
		}
		if !ok {
			return o, flag + " needs a value"
		}
	}
	switch {
	case o.url == "":
		return o, "a box address is required"
	case o.core != "" && !remote.ValidCoreKey(o.core):
		return o, "--core-key is the 64 hex digits of the box core's key fingerprint"
	case o.pin == "":
		return o, "--pin is required: the box's key fingerprint, from its admin or `frostline serve` (there is no certificate authority to ask)"
	}
	return o, ""
}

func (app *frontend) login(ctx context.Context, args []string, jsonMode bool, fail failFn) (int, bool) {
	// every version goes to the invite parser, which tells an older one from a damaged one
	if len(args) > 0 && strings.HasPrefix(args[0], "flinv") {
		return app.loginInvite(ctx, args, jsonMode, fail)
	}
	opts, problem := parseLogin(args)
	if problem != "" {
		return fail(render.ClientUsage, problem, loginUsage)
	}
	if opts.name == "" {
		if opts.name = remote.HostName(opts.url); opts.name == "" {
			return fail(render.ClientUsage, "name this context with --name", loginUsage)
		}
	}
	token, err := app.readToken(ctx, opts.tokenFile)
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	build, err := app.build()
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	store, err := app.openStore(true)
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	defer store.Close()
	c := &remote.Context{Name: opts.name, URL: opts.url, Pin: opts.pin, Device: opts.device, Core: opts.core}
	if err = remote.Login(ctx, store, c, token, build); err != nil {
		return app.remoteFailure("login", jsonMode, err), true
	}
	current, _ := store.Current()
	return app.printResult(jsonMode, struct {
		Command string `json:"cmd"`
		Name    string `json:"name"`
		URL     string `json:"url"`
		Current string `json:"current"`
		OK      bool   `json:"ok"`
	}{"login", c.Name, c.URL, current, true}, fmt.Sprintf("logged in to %s as context %s (current: %s)", c.URL, c.Name, current)), true
}

// loginInvite is `frostline login flinv3:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE`: the invite carries the box's key pin and a one-time code, so
// there is no token to paste. --pin, --token-file and a second address are refused (the invite is the whole credential).
// --address HOST:PORT says where this machine reaches that box when it is not the invite's address (an ssh tunnel, another
// route). It changes where the front connects and nothing about whom it trusts: only the invite's pinned key is accepted,
// before the code is sent.
// --set-origin is the installer's: this front came from this box, so only this box may update it on its own; the sequence
// number of the manifest the invite's core key verified is remembered, and no older build set is ever accepted from it
// (REVIEW-1690 B1, S1).
func (app *frontend) loginInvite(ctx context.Context, args []string, jsonMode bool, fail failFn) (int, bool) {
	inv, err := remote.ParseInvite(args[0])
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	const only = "an invite takes only --address, --name, --default-device and --set-origin"
	setOrigin := false
	var rest []string
	for i := 1; i < len(args); i++ {
		a := args[i]
		switch flag, value, inline := strings.Cut(a, "="); {
		case flag == "--address":
			if !inline && i+1 < len(args) {
				i++
				value = args[i]
			}
			var ok bool
			if inv.Host, inv.Port, ok = parseAddress(value); !ok {
				return fail(render.ClientUsage, "--address is HOST:PORT, where this machine reaches the box (127.0.0.1:7401, [::1]:7401)", loginUsage)
			}
			continue
		case a == "--set-origin":
			setOrigin = true
			continue
		case flag == "--pin" || flag == "--token-file" || flag == "--core-key" || flag == "--set-origin":
			return fail(render.ClientUsage, only, loginUsage)
		}
		rest = append(rest, a)
	}
	opts, problem := parseLogin(append([]string{inv.URL(), "--pin", inv.PinString()}, rest...))
	if problem != "" {
		return fail(render.ClientUsage, only, loginUsage)
	}
	if opts.name == "" {
		if opts.name = remote.HostName(inv.URL()); opts.name == "" {
			return fail(render.ClientUsage, "name this context with --name", loginUsage)
		}
	}
	build, err := app.build()
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	store, err := app.openStore(true)
	if err != nil {
		return fail(render.ClientUsage, err.Error(), loginUsage)
	}
	defer store.Close()
	c := &remote.Context{Name: opts.name, Device: opts.device}
	done, err := remote.LoginInvite(ctx, store, c, inv, build, setOrigin)
	if err == nil && setOrigin {
		if err = store.SetOrigin(&remote.Origin{Core: c.Core, Context: c.Name, Seq: done.Seq}); err != nil {
			err = fmt.Errorf("%w: %w", err, remote.ErrInviteSpent)
		}
	}
	if errors.Is(err, https.ErrAuth) && !errors.Is(err, remote.ErrInviteSpent) {
		return writeCommandError(app.stdout, app.stderr, "login", jsonMode, render.ClientPermission,
			"the box did not accept this invite (it may be used, expired or for another account)", "ask the box's admin for a new invite", 2), true
	}
	if err != nil {
		return app.remoteFailure("login", jsonMode, err), true
	}
	current, _ := store.Current()
	human := fmt.Sprintf("logged in to %s as context %s (current: %s)", c.URL, c.Name, current)
	if done.Stale {
		human += "\nthis client is older than the box's kit: run `frostline update` before the first call"
	}
	return app.printResult(jsonMode, struct {
		Command string `json:"cmd"`
		Name    string `json:"name"`
		URL     string `json:"url"`
		Current string `json:"current"`
		Stale   bool   `json:"client_update,omitempty"`
		OK      bool   `json:"ok"`
	}{"login", c.Name, c.URL, current, done.Stale, true}, human), true
}

var addressHost = regexp.MustCompile(`^[A-Za-z0-9.:_-]+$`)

// parseAddress is a --address value: a name or address and a port, in the characters an invite and the installer allow.
func parseAddress(text string) (string, int, bool) {
	host, portText, err := net.SplitHostPort(text)
	if err != nil || !addressHost.MatchString(host) {
		return "", 0, false
	}
	port, err := strconv.Atoi(portText)
	if err != nil || port < 1 || port > 65535 {
		return "", 0, false
	}
	return host, port, true
}

// readToken takes the token from a file, or from stdin: a pipe is read whole, a terminal is asked without echo.
func (app *frontend) readToken(ctx context.Context, file string) (string, error) {
	var raw string
	switch {
	case file != "":
		f, err := callerio.OpenFile(ctx, file)
		if err != nil {
			return "", err
		}
		defer func() { _ = f.Close() }()
		data, err := io.ReadAll(io.LimitReader(f, maxTokenRead))
		if err != nil {
			return "", fmt.Errorf("read %s: %w", file, err)
		}
		raw = string(data)
	default:
		if in, ok := app.stdin.(*os.File); ok && in != nil {
			if isTTY, _ := terminal(in); isTTY {
				_, _ = fmt.Fprint(app.stderr, "Token (from `frostline serve token create`, not shown as you paste it): ")
				line, err := readHidden(in)
				_, _ = fmt.Fprintln(app.stderr)
				if err != nil {
					return "", fmt.Errorf("read the token: %w", err)
				}
				raw = line
				break
			}
		}
		if app.stdin == nil {
			return "", errors.New("pass the token on stdin or with --token-file")
		}
		data, err := io.ReadAll(io.LimitReader(bufio.NewReader(app.stdin), maxTokenRead))
		if err != nil {
			return "", fmt.Errorf("read the token: %w", err)
		}
		raw = string(data)
	}
	token := strings.TrimSpace(raw)
	if !remote.ValidToken(token) {
		return "", errors.New("the token must be one line of printable characters (at most 4096)")
	}
	return token, nil
}

type contextRow struct {
	Name    string `json:"name"`
	URL     string `json:"url"`
	Pin     string `json:"pin"`
	Device  string `json:"device,omitempty"`
	Current bool   `json:"current"`
}

func (app *frontend) contextVerb(args []string, jsonMode bool, fail failFn) (int, bool) {
	if len(args) == 0 || (args[0] != "ls" && len(args) != 2) || (args[0] == "ls" && len(args) != 1) {
		return fail(render.ClientUsage, "usage: "+contextUsage, contextUsage)
	}
	store, err := app.openStore(false)
	if err != nil {
		return fail(render.ClientUsage, err.Error(), contextUsage)
	}
	defer store.Close()
	if store.Empty() && args[0] != "ls" {
		return fail(render.ClientUsage, "no context "+args[1], "frostline login URL --pin PIN")
	}
	switch args[0] {
	case "ls":
		rows := []contextRow{}
		current := ""
		if !store.Empty() {
			list, cur, lerr := store.List()
			if lerr != nil {
				return fail(render.ClientUsage, lerr.Error(), contextUsage)
			}
			current = cur
			for _, c := range list {
				rows = append(rows, contextRow{Name: c.Name, URL: c.URL, Pin: c.Pin, Device: c.Device, Current: c.Name == cur})
			}
		}
		var human strings.Builder
		for _, r := range rows {
			mark := "  "
			if r.Current {
				mark = "* "
			}
			fmt.Fprintf(&human, "%s%s  %s\n", mark, r.Name, r.URL)
		}
		if len(rows) == 0 {
			human.WriteString("no contexts: calls go to this machine's own core (frostline login URL --pin PIN adds a box)\n")
		}
		return app.printResult(jsonMode, struct {
			Command  string       `json:"cmd"`
			Current  string       `json:"current"`
			Contexts []contextRow `json:"contexts"`
			OK       bool         `json:"ok"`
		}{"context ls", current, rows, true}, strings.TrimRight(human.String(), "\n")), true
	case "use":
		if err = store.Use(args[1]); err != nil {
			return fail(render.ClientUsage, err.Error(), "frostline context ls")
		}
		return app.printResult(jsonMode, struct {
			Command string `json:"cmd"`
			Current string `json:"current"`
			OK      bool   `json:"ok"`
		}{"context use", args[1], true}, "using context "+args[1]), true
	case "rm":
		if err = store.Remove(args[1]); err != nil {
			return fail(render.ClientUsage, err.Error(), "frostline context ls")
		}
		return app.printResult(jsonMode, struct {
			Command string `json:"cmd"`
			Name    string `json:"name"`
			OK      bool   `json:"ok"`
		}{"context rm", args[1], true}, "removed context "+args[1]), true
	}
	return fail(render.ClientUsage, "usage: "+contextUsage, contextUsage)
}

// remoteFailure reports a failed remote step with the typed kind the box gave, and the next step it implies.
func (app *frontend) remoteFailure(verb string, jsonMode bool, err error) int {
	var update *https.UpdateRequired
	var refused *https.RemoteError
	switch {
	case errors.As(err, &update):
		return writeCommandError(app.stdout, app.stderr, verb, jsonMode, render.ClientUsage, err.Error(), "frostline update", 2)
	case errors.Is(err, https.ErrAuth):
		code := 2
		if verb == "forward" {
			code = lforward.ExitTokenRefused // the laptop's forward daemon tells a refused token from a dropped line by this
		}
		return writeCommandError(app.stdout, app.stderr, verb, jsonMode, render.ClientPermission, "the box refused the token", "ask the box's admin for a new token", code)
	case errors.Is(err, https.ErrPin):
		return writeCommandError(app.stdout, app.stderr, verb, jsonMode, render.ClientUsage, "the box's key does not match the pin", "check the fingerprint with the box's admin", 2)
	case errors.As(err, &refused), errors.Is(err, remote.ErrContext):
		code := 2
		if verb == "forward" && refused != nil && refused.Kind == https.KindScope {
			code = lforward.ExitOutsideScope
		}
		return writeCommandError(app.stdout, app.stderr, verb, jsonMode, render.ClientUsage, err.Error(), "frostline context ls", code)
	default:
		return writeFailure(app.stderr, err)
	}
}

// underServe reports a front that serve runs on the box, or that such a front started: a pipe's tool calls included.
func (app *frontend) underServe() bool {
	return app.getenv(session.PipeEnv) != "" || app.getenv("FROSTLINE_SERVE_CHILD") != ""
}

// resolveRemote picks the call's context (the --context flag, FROSTLINE_CONTEXT, else the current one) and dials it. It
// returns nil for a local call.
func (app *frontend) resolveRemote(name string) (remoteCaller, remote.Resolved, error) {
	// What serve runs on the box stays on the box: a context saved there would send a remote caller's work elsewhere.
	if !app.contextsAllowed() || (name == "" && app.underServe()) {
		return nil, remote.Resolved{}, nil // never opens the store
	}
	if name == "" {
		name = app.getenv("FROSTLINE_CONTEXT")
	}
	store, err := app.openStore(false)
	if err != nil {
		return nil, remote.Resolved{}, err
	}
	defer store.Close()
	rc, chosen, err := store.Resolve(name)
	if err != nil || !chosen {
		return nil, remote.Resolved{}, err
	}
	if app.dial != nil {
		caller, derr := app.dial(rc)
		return caller, rc, derr
	}
	build, err := app.build()
	if err != nil {
		return nil, remote.Resolved{}, err
	}
	caller, err := remote.Dial(&rc, build, "")
	if err != nil {
		return nil, remote.Resolved{}, err
	}
	return caller, rc, nil
}

// remoteRefusal says why a command cannot run through a remote context, or "" when it can: only verbs the member's core
// answers do (registered core or public). The rest still run on the box, and the refusal names why.
func remoteRefusal(command string) string {
	switch command {
	case "mcp":
		return "" // a pipe to the box's MCP server (remoteMCP)
	case "forward":
		return "" // ls and address are reads the box's core answers; agent is the box end of a tunnel, a stream serve carries
	case "rn", "skill":
		return "" // the front answers both itself on this machine: rn drives the box through its own tokened calls (rnCommand)
	}
	// Core and public verbs are registered with the core; the rest still run in Python on the box.
	if status, known := schema.CoreRoute(command); known && (status == schema.RouteCore || status == schema.RoutePublic) {
		return ""
	}
	return "frostline " + command + " is box-only: " + boxOnlyReason(command)
}

// boxOnlyReason is why a refused command needs a shell on the box.
func boxOnlyReason(command string) string {
	switch command {
	case "serve":
		return "it runs the box's own HTTPS endpoint, which this context is connected to"
	case "token":
		return "tokens are made and revoked by their owner in a shell on the box, so a stolen token cannot make another"
	case "team":
		return "team membership is an administrator's, changed in a shell on the box"
	case "setup":
		return "it prepares the box's own host"
	}
	return "the box's service does not answer it through a context in this release"
}

// sshNext is the command that does on the box what a context cannot.
func sshNext(rc *remote.Resolved, tokens []string) string {
	host := remote.HostName(rc.URL)
	if host == "" {
		host = "BOX"
	}
	command := "COMMAND"
	if len(tokens) > 0 && extensionName(tokens[0]) {
		command = tokens[0]
	}
	return "ssh YOU@" + host + " frostline " + command
}
