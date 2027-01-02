package main

import (
	"context"
	"errors"
	"os"

	"frostline/api/wire"
	"frostline/cli/agentdevice"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/domain/nextstep"
	"frostline/render"
)

// routeAgentDevice runs `frostline agent-device` (cli/agentdevice) through this front's call path. Serve never speaks it.
func (app *frontend) routeAgentDevice(ctx context.Context, tokens []string, jsonMode bool, contextName string, device wire.DeviceID) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "agent-device" {
		return 0, false
	}
	if agentdevice.ReaperAsked(app.getenv) { // a launch's watcher: it ends the client's process group with the launch
		return agentdevice.Reap(), true
	}
	configOut, command, problem := agentdevice.ParseArgs(tokens[1:])
	switch {
	case app.uid != nil && app.uid() == 0:
		problem = "run frostline agent-device as your own account without sudo"
	case problem == "" && device == "":
		problem = "--device NAME is required: the adapter serves one named device"
	}
	if problem != "" {
		return app.refuse("agent-device", jsonMode, render.ClientUsage, problem, nextstep.Frostline("help", "agent-device"), 2), true
	}
	send, rc, err := app.frontSend(contextName)
	if err != nil {
		return app.remoteFailure("agent-device", jsonMode, err), true
	}
	o := agentdevice.Options{Front: agentdevice.OwnFront(app.executable, contextName, string(device)),
		Core:  &agentdevice.FrontCore{Send: send, Device: device, Origin: callOrigin(app.lookupEnv)},
		Admit: agentdevice.KernelAdmission(), Stderr: app.stderr, Device: string(device), ConfigOut: configOut,
		RuntimeDir: app.getenv("XDG_RUNTIME_DIR"), StateDir: local.StateDir(), Env: os.Environ(), Command: command, Remote: rc != nil}
	if rc != nil {
		o.Gone = func() bool { return app.contextGone(rc.Name) }
	}
	return agentdevice.Run(ctx, &o), true
}

// frontSend is this front's call path for a front command: serve through the named context, else the core on this
// machine; rc is the context, nil for the core.
func (app *frontend) frontSend(contextName string) (agentdevice.Send, *remote.Resolved, error) {
	caller, resolved, err := app.resolveRemote(contextName)
	if err != nil {
		return nil, nil, err
	}
	var rc *remote.Resolved
	if caller != nil {
		rc = &resolved
	}
	return func(ctx context.Context, call *wire.Call, streams local.Streams, sink local.ArtifactSink) (wire.Exit, error) {
		if caller != nil {
			return caller.Call(ctx, call, &callerio.Transfer{}, streams, nil, sink)
		}
		return app.client.Call(ctx, call, nil, streams, nil, sink)
	}, rc, nil
}

// contextGone reports a context the store no longer has.
func (app *frontend) contextGone(name string) bool {
	store, err := app.openStore(false)
	if err != nil {
		return errors.Is(err, remote.ErrContext)
	}
	defer store.Close()
	_, err = store.Get(name)
	return errors.Is(err, remote.ErrNoContext)
}
