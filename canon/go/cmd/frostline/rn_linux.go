package main

import (
	"os"

	"frostline/api/wire"
	"frostline/cli/rn"
)

// rnBoxCLI is how `rn` on the box calls the front: through the installed wrapper, as an extension child of the caller's own
// account. A non-empty second value is why it may not run.
func (app *frontend) rnBoxCLI(device wire.DeviceID, jsonMode bool) (rn.CLI, string) {
	if !extensionCallerAllowed(os.Getuid(), os.Geteuid(), app.lookupEnv) {
		return rn.CLI{}, "frostline rn runs as your Unix account, not as root"
	}
	wrapper := app.boxFront
	if wrapper == "" {
		wrapper = installedWrapper()
	}
	environ := extensionEnv(wrapper, device, jsonMode)
	return rn.CLI{Argv: []string{wrapper}, Env: environ}, ""
}
