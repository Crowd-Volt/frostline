//go:build linux

package main

import (
	"context"

	"frostline/adapters/workspace"
	"frostline/cli/serve"
)

// unitCommand runs the hidden commands of the member's user units (cli/serve).
func (app *frontend) unitCommand(ctx context.Context, argv []string) (int, bool) {
	home, _ := app.serveHome()
	host := &serve.UnitHost{
		Out: app.stdout, Err: app.stderr, Socket: app.client.Socket, Kit: configuredKit(), Home: home, UID: app.euid(),
		Origin:  callOrigin(app.lookupEnv),
		Protect: workspace.ProtectProcess,
	}
	return serve.RunUnitCommand(ctx, host, argv)
}
