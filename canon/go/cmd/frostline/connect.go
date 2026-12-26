package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strings"

	"frostline/cli/remote"
	"frostline/cli/selfcall"
	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/cli/team"
	"frostline/domain/nextstep"
	"frostline/render"
)

// installerEnv marks the connect the installer runs on the laptop; shownAsEnv is how the person runs the installed client.
const (
	installerEnv = "FROSTLINE_CONNECT_INSTALLER"
	shownAsEnv   = "FROSTLINE_SHOWN_AS"
)

// connectVerb is `connect` or the box's `_connect`.
func connectVerb(word string) bool { return word == "connect" || word == "_connect" }

// routeConnect answers `connect` and the box's `_connect`, after routeContexts refused root and every restricted origin.
// `frostline connect` on a box, run by ssh with no terminal at either end for the laptop's one line
// (`ssh BOX frostline connect BOX | sh`), prints the installer (team.ConnectScript); anywhere else it connects this machine to
// the box it names (remote.Connect).
func (app *frontend) routeConnect(ctx context.Context, tokens []string, jsonMode bool) int {
	refuse := func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
		return app.refuse(tokens[0], jsonMode, kind, message, next, code)
	}
	if tokens[0] == "_connect" || app.boxSide() {
		env := team.Env{Out: app.stdout, Err: app.stderr, Interfaces: servebox.SystemInterfaces, Admin: &app.admin, Euid: app.euid(),
			Origin: callOrigin(app.originLookup), Owner: &team.Owner{Socket: app.client.Socket, Home: app.getenv("HOME")},
			Kit: configuredKit(), Fail: refuse}
		if tokens[0] == "connect" {
			return team.ConnectScript(&env, tokens[1:])
		}
		return team.Route(ctx, &env, tokens, jsonMode)
	}
	return app.connect(ctx, tokens[1:], jsonMode, refuse)
}

// boxSide reports the box's end of the laptop's one line: ssh ran this front (SSH_CONNECTION) with a pipe, not a terminal, on
// stdin and stdout, the installer did not, and this front's kit ships client builds (a laptop's front has none).
func (app *frontend) boxSide() bool {
	if app.getenv(installerEnv) != "" || app.getenv("SSH_CONNECTION") == "" {
		return false
	}
	for _, f := range []any{app.stdin, selfcall.Stream(app.stdout)} {
		file, ok := f.(*os.File)
		if !ok {
			return false
		}
		if tty, _ := terminal(file); tty {
			return false
		}
	}
	_, err := serve.LoadBuilds(configuredKit())
	return err == nil
}

// connect is the laptop's connect, and its last line: that it works, and the command to type next.
func (app *frontend) connect(ctx context.Context, args []string, jsonMode bool, refuse func(render.ClientErrorKind, string, nextstep.Step, int) int) int {
	build, err := app.build()
	if err != nil {
		return refuse(render.ClientUsage, err.Error(), nextstep.Help("connect"), 2)
	}
	dir, err := app.configDir()
	if err != nil {
		return refuse(render.ClientUsage, err.Error(), nextstep.Help("connect"), 2)
	}
	done, err := remote.Connect(ctx, &remote.ConnectInput{Say: app.stderr, ConfigDir: dir, Args: args, Build: build, Installer: app.getenv(installerEnv) != ""})
	var failed *remote.Failure
	if errors.As(err, &failed) {
		return refuse(failed.Kind, failed.Message, failed.Next, failed.Code)
	}
	if err != nil {
		return app.remoteFailure("connect", jsonMode, err)
	}
	fl := "frostline"
	if shown := app.getenv(shownAsEnv); shown != "" && !strings.ContainsAny(shown, "\n\r\x1b'") {
		fl = shown
		if strings.ContainsAny(fl, " \"$`\\") {
			fl = "'" + fl + "'"
		}
	}
	human := fmt.Sprintf("Connected to %s over ssh: frostline on this machine now runs on its devices.\nNext: %s up settings", done.Name, fl)
	if done.Already {
		human = fmt.Sprintf("Already connected to %s over ssh.\nNext: %s up settings", done.Name, fl)
	}
	if done.Stale {
		human += "\nThis client is older than the box's kit: " + fl + " update"
	}
	return app.printResult(jsonMode, struct {
		Command string `json:"cmd"`
		Name    string `json:"name"`
		Stale   bool   `json:"client_update,omitempty"`
		Already bool   `json:"already,omitempty"`
		OK      bool   `json:"ok"`
	}{"connect", done.Name, done.Stale, done.Already, true}, human)
}
