//go:build linux

package main

import (
	"encoding/json"
	"fmt"
	"testing"

	"frostline/api/wire"
)

// `_team-enroll` runs before the front's origin checks, so it must tell the core who is asking: a forced-command key, an MCP or
// serve child (or an extension's) is not a direct shell, and the core refuses each mint and revoke from it. The arbiter's run has
// no marker (systemd-run --user with FROSTLINE_HOME only) and stays cli.
func TestTeamEnrollSendsTheCallersOrigin(t *testing.T) {
	for _, tc := range []struct {
		name    string
		origin  wire.Origin
		markers []string
	}{
		{name: "arbiter", origin: wire.OriginCLI, markers: []string{"FROSTLINE_HOME=/opt/frostline"}},
		{name: "ssh-forced", origin: wire.OriginSSHForced, markers: []string{"SSH_ORIGINAL_COMMAND=frostline _team-enroll"}},
		{name: "mcp-child", origin: wire.OriginMCP, markers: []string{"FROSTLINE_MCP_CHILD"}},
		{name: "serve-child", origin: wire.OriginServe, markers: []string{"FROSTLINE_SERVE_CHILD"}},
		{name: "extension-child", origin: wire.OriginExtension, markers: []string{"FROSTLINE_EXTENSION_CHILD"}},
	} {
		for _, argv := range [][]string{{"_team-enroll", "mint", "alice"}, {"_team-enroll", "revoke", "0123456789ab"}} {
			t.Run(tc.name+"/"+argv[1], func(t *testing.T) {
				_, _ = fakeDispatch(t, tc.markers, argv, func(conn *wire.Conn, call *wire.Call) error {
					var args map[string]string
					if err := json.Unmarshal(call.Args, &args); err != nil {
						return err
					}
					if call.Verb != "_enroll" || args["action"] != argv[1] || call.Origin != tc.origin {
						return fmt.Errorf("frame %s %v origin %q, want _enroll %s origin %q", call.Verb, args, call.Origin, argv[1], tc.origin)
					}
					return conn.Send(wire.Exit{Code: 0})
				})
			})
		}
	}
}
