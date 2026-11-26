package serve

import (
	"context"
	"errors"
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/api/wire"
)

// REVIEW-1676-1678-1679, #1679 findings 1 to 3: arguments and defaults that reach past a pinned device. Each case is a
// call a device-pinned token (pinned to alice-2) can make through serve and that reads or changes another device's run,
// state or data, or a box path; each must be refused (resolving only the pinned device in the core is the follow-up that could
// allow some of them again).
func TestPinnedTokenCannotReachPastItsDevice(t *testing.T) {
	p := testPolicy(t)
	drive := https.Grant{Name: "agent", Scopes: []https.Scope{ScopeDrive}, Devices: []wire.DeviceID{"alice-2"}}
	admin := https.Grant{Name: "root", Scopes: []https.Scope{ScopeAdmin}, Devices: []wire.DeviceID{"alice-2"}}
	for _, c := range []struct { //nolint:govet // a test table read top to bottom
		grant https.Grant
		why   string
		argv  []string
	}{
		// 1. the implicit "last" run: with no session on alice-2, _run_arg('last') falls back to the member's newest run on ANY device
		{drive, "logs --launcher reads the member's newest run anywhere", []string{"logs", "--launcher"}},
		{drive, "logs --service reads the member's newest run anywhere", []string{"logs", "--service", "list"}},
		{drive, "report bundles the member's newest run anywhere", []string{"report"}},
		{drive, "doctor explains the member's newest run anywhere", []string{"doctor"}},
		// 2. run references the flag list does not name
		{drive, "doctor RUN names another device's run", []string{"doctor", "bob-run-1"}},
		{drive, "wait --for run-done names another device's run", []string{"wait", "--for", "run-done agent-20261117T224057-961439950"}},
		{drive, "wait --for file stats any box path as the service user", []string{"wait", "--for", "file /var/lib/frostline/state/devices/alice-1/session.json"}},
		// 3. app data held by another session
		{drive, "up --take-over-data ends the session (possibly on another device) holding the data", []string{"up", "MyApp", "--take-over-data", "s-123"}},
		// 4. a pinned admin token: Code Mode d.on(NAME), mcp --device, autopsy --run
		{admin, "run -c drives any device through d.on", []string{"run", "-c", "d.on('alice-1').down()"}},
		{admin, "mcp --device names another device", []string{"mcp", "--device", "alice-1"}},
		{admin, "autopsy --run names another device's run", []string{"autopsy", "--run", "bob-run-1"}},
	} {
		err := p.Admit(context.Background(), c.grant, realArgs(t, c.argv...))
		if !errors.Is(err, https.ErrScope) {
			t.Errorf("pinned %s %q admitted (%v): %s", c.grant.Scopes[0], strings.Join(c.argv, " "), err, c.why)
		}
	}
}
