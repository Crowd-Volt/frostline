package team

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"

	"frostline/api/wire"
	"frostline/cli/serve"
)

// userUnits is the account's own systemd user manager.
type userUnits struct{}

func systemctlUser(ctx context.Context, args ...string) error {
	cmd := exec.CommandContext(ctx, "systemctl", append([]string{"--user"}, args...)...) // #nosec G204 -- fixed words and this package's unit names
	cmd.Env = os.Environ()
	if os.Getenv("XDG_RUNTIME_DIR") == "" { // a shell with no login session: the manager's bus is in the runtime directory
		cmd.Env = append(cmd.Env, "XDG_RUNTIME_DIR="+serve.RuntimeDir())
	}
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	if err := cmd.Run(); err != nil {
		said := strings.TrimSpace(out.String())
		return fmt.Errorf("systemctl --user %s: %w: %s", strings.Join(args, " "), err, said[:min(len(said), 300)])
	}
	return nil
}

// Enabled reports a unit the manager starts at boot.
func (userUnits) Enabled(ctx context.Context, unit string) bool {
	return systemctlUser(ctx, "is-enabled", "--quiet", unit) == nil
}

// Start enables and starts units. A unit that gave up after failing is tried again.
func (userUnits) Start(ctx context.Context, units ...string) error {
	_ = systemctlUser(ctx, append([]string{"reset-failed"}, units...)...) // fails for a unit that never ran: nothing to reset
	return systemctlUser(ctx, append([]string{"enable", "--now"}, units...)...)
}

// Restart restarts a unit that runs with settings it read before they changed.
func (userUnits) Restart(ctx context.Context, unit string) error {
	return systemctlUser(ctx, "restart", unit)
}

// coreEnroll asks the account's own core the way `team invite` does for a member (serve.RunEnroll).
func coreEnroll(socket string) func(context.Context, string, string) (json.RawMessage, error) {
	return func(ctx context.Context, action, value string) (json.RawMessage, error) {
		var out, errs bytes.Buffer
		if serve.RunEnroll(ctx, &out, &errs, socket, wire.OriginCLI, action, value) != 0 {
			return nil, errors.New(strings.TrimSpace(strings.TrimPrefix(errs.String(), "frostline:")))
		}
		return bytes.TrimSpace(out.Bytes()), nil
	}
}
