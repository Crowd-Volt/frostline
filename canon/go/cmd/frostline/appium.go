package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/signal"
	"syscall"
	"time"

	"frostline/cli/appium"
	"frostline/cli/selfcall"
	"frostline/internal/teambox"
	"frostline/render"
)

// appiumTeamBox is whether this is a team box (tests stand in their own records).
var appiumTeamBox = func() bool { return teambox.Is(teambox.NamespaceRecord, teambox.File) }

// routeAppium runs `frostline appium` (cli/appium) in the front: WebDriverAgent as a UI test of this same front, on the box.
func (app *frontend) routeAppium(ctx context.Context, tokens []string, jsonMode bool, contextName, device string) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "appium" {
		return 0, false
	}
	refuse := func(kind render.ClientErrorKind, message string) (int, bool) {
		return writeCommandError(app.stdout, app.stderr, "appium", jsonMode, kind, message, "frostline help appium", 2), true
	}
	options, problem := appium.Parse(tokens[1:])
	switch {
	case problem != "":
		return refuse(render.ClientUsage, problem)
	case app.uid != nil && app.uid() == 0:
		return refuse(render.ClientUsage, "run frostline appium as your own account without sudo")
	case appiumTeamBox():
		// WebDriverAgent answers anyone on the box's loopback: another member could drive this device.
		return refuse(render.ClientPermission, "frostline appium runs on a box of one account: on a team box another member could reach WebDriverAgent's port")
	}
	if caller, _, err := app.resolveRemote(contextName); err != nil {
		return app.remoteFailure("appium", jsonMode, err), true
	} else if caller != nil {
		return refuse(render.ClientUsage, "frostline appium runs on the box itself: run it there and forward the port (ssh -L 127.0.0.1:8100:127.0.0.1:8100 BOX)")
	}
	if device == "" {
		device = appium.DefaultDevice
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP) // each ends WDA and the device, then the stage goes
	defer stop()
	limit := time.Duration(options.Minutes)*time.Minute + 10*time.Minute // the test's own --minutes ends it first
	code, failure := appium.Run(ctx, &options, device, &appium.Env{
		Call: func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
			return selfcall.Run(ctx, &selfcall.Call{Progress: progress, Executable: executable, Device: device, Args: args, Timeout: limit})
		},
		Status: appium.HTTPStatus, Free: appium.PortFree, Owned: appium.OwnedBy("/proc/net", os.Getuid()),
		Stdout: app.stdout, Stderr: app.stderr, TempDir: os.TempDir(),
		Poll: time.Second, ReadyWait: 15 * time.Minute, JSON: jsonMode,
	})
	if failure != nil {
		kind := render.ClientErrorKind(failure.Kind)
		return writeCommandError(app.stdout, app.stderr, "appium", jsonMode, kind, failure.Message, "frostline help appium", failure.Code), true
	}
	if jsonMode {
		data, _ := json.Marshal(map[string]any{"ok": true, "cmd": "appium", "stopped": true})
		_, _ = fmt.Fprintln(app.stdout, string(data))
	} else {
		_, _ = fmt.Fprintln(app.stderr, "frostline appium: stopped")
	}
	return code, true
}
