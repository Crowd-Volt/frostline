package main

import (
	"context"

	"frostline/api/wire"
	"frostline/cli/agentdevice"
	"frostline/cli/devicehub"
	"frostline/domain/nextstep"
	"frostline/render"
)

// routeDeviceHub runs the hidden `frostline _device-hub` (cli/devicehub) through this front's call path: a direct shell
// of the account only, never root or a restricted origin, since it serves the account's devices on 127.0.0.1.
func (app *frontend) routeDeviceHub(ctx context.Context, tokens []string, jsonMode bool, contextName string, device wire.DeviceID) (int, bool) {
	if len(tokens) == 0 || tokens[0] != devicehub.Command {
		return 0, false
	}
	o, problem := devicehub.ParseArgs(tokens[1:])
	devicehub.ForThisBox(&o, app.getenv)
	switch {
	case app.uid != nil && app.uid() == 0:
		problem = "run the device hub as your own account without sudo"
	case problem == "" && restrictedOrigin(app.lookupEnv):
		problem = "the device hub needs a direct shell as your Unix account"
	case problem == "" && o.ConfigDir == "":
		problem = "set HOME or XDG_CONFIG_HOME: the hub keeps its token there"
	}
	if problem != "" {
		return app.refuse("device-hub", jsonMode, render.ClientUsage, problem, nextstep.Step{}, 2), true
	}
	send, _, err := app.frontSend(contextName)
	if err != nil {
		return app.remoteFailure("device-hub", jsonMode, err), true
	}
	o.Send, o.Admit, o.Stderr, o.Origin, o.Device = send, agentdevice.KernelAdmission(), app.stderr, callOrigin(app.lookupEnv), string(device)
	return devicehub.Run(ctx, &o), true
}
