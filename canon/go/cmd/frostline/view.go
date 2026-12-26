package main

import (
	"context"
	"errors"
	"os"

	"frostline/cli/local"
	"frostline/cli/view"
	"frostline/domain/nextstep"
	"frostline/render"
)

// routeView runs `frostline view` (cli/view) on this machine, as this account. Its link holds the account's token, so it is
// shown only to a direct shell: an agent's call, a forced-command key or a context never starts or reads it.
func (app *frontend) routeView(ctx context.Context, tokens []string, jsonMode bool, contextName string) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "view" {
		return 0, false
	}
	refuse := func(kind render.ClientErrorKind, message string, next nextstep.Step) (int, bool) {
		return app.refuse("view", jsonMode, kind, message, next, 2), true
	}
	options, problem := view.ParseArgs(tokens[1:])
	switch {
	case problem != "":
		return refuse(render.ClientUsage, problem, nextstep.Help("view"))
	case contextName != "" || app.getenv("FROSTLINE_CONTEXT") != "":
		return refuse(render.ClientUsage, "frostline view runs on the box, not through a context",
			nextstep.Words("run view in a shell on the box; ssh -N -L with the port of its link then carries it to this machine"))
	case app.uid != nil && app.uid() == 0:
		return refuse(render.ClientPermission, "run frostline view as your own account, not as root", nextstep.Words("run it as your own account"))
	case restrictedOrigin(app.lookupEnv):
		return refuse(render.ClientPermission, "frostline view needs a direct shell as your Unix account: its link holds your token",
			nextstep.Words("run view in your own terminal"))
	}
	env := view.Env{Kit: configuredKit(), CLI: viewCLI(), State: local.StateDir(), Home: app.getenv("HOME"), Units: view.UserUnits()}
	if env.Home == "" {
		env.Home, _ = os.UserHomeDir()
	}
	if options.Stop {
		if err := view.Stop(ctx, &env); err != nil {
			return writeFailure(app.stderr, err), true
		}
		return app.printResult(jsonMode, map[string]any{"ok": true, "cmd": "view", "stopped": true}, "frostline view: stopped"), true
	}
	link, err := view.Run(ctx, &options, &env)
	var refusal *view.Refusal
	if errors.As(err, &refusal) {
		return refuse(render.ClientUsage, refusal.Message, refusal.Next)
	}
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	reply := map[string]any{"ok": true, "cmd": "view", "url": link.URL, "listen": link.Listen, "scene": link.Scene}
	return app.printResult(jsonMode, reply, "Frostline view: "+link.URL+"\n"+link.Said), true
}

// viewCLI is the frostline the server runs for each device call: the installed front, else this one.
func viewCLI() string {
	if _, err := os.Stat(installedWrapper()); err == nil {
		return installedWrapper()
	}
	executable, _ := os.Executable()
	return executable
}
