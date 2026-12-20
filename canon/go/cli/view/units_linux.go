package view

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
)

const (
	systemdRun = "/usr/bin/systemd-run"
	systemctl  = "/usr/bin/systemctl"
)

// UserUnits is the account's own systemd user manager. The server is a transient unit: it lives until --stop, a crash or
// the manager's end, and starts again only when the verb is run again.
func UserUnits() Units { return userUnits{} }

type userUnits struct{}

// MainPID is the unit's main process; a unit the manager does not know answers 0.
func (userUnits) MainPID(ctx context.Context) (int, error) {
	out, err := manager(ctx, systemctl, "--user", "show", Unit, "-p", "MainPID", "--value")
	if err != nil {
		return 0, err
	}
	pid, err := strconv.Atoi(strings.TrimSpace(out))
	if err != nil {
		return 0, fmt.Errorf("systemctl --user show %s: MainPID %q", Unit, strings.TrimSpace(out))
	}
	return pid, nil
}

// Start runs the server as a Type=notify unit: systemd-run returns once live.py has bound its port and written its ready
// file (it says READY=1 only then), and fails when live.py ends first. The unit's journal gets what live.py writes, which
// never holds the token.
func (userUnits) Start(ctx context.Context, argv []string) error {
	_, _ = manager(ctx, systemctl, "--user", "reset-failed", Unit) // a unit that ended in failure keeps its name until reset
	args := []string{"--user", "--quiet", "--collect", "--unit", Unit, "-p", "Type=notify", "-p", "NotifyAccess=main",
		"-p", "Description=Frostline view (frostline view)", "-p", "KillMode=mixed", "-p", "TimeoutStartSec=60"}
	if state, set := os.LookupEnv("FROSTLINE_STATE"); set { // the user manager does not have this shell's
		args = append(args, "--setenv", "FROSTLINE_STATE="+state)
	}
	args = append(args, "--")
	args = append(args, argv...)
	if _, err := manager(ctx, systemdRun, args...); err != nil {
		return fmt.Errorf("the view server did not start: %w (journalctl --user -u %s says why)", err, Unit)
	}
	return nil
}

// Stop stops the unit; one that is not loaded is no error.
func (userUnits) Stop(ctx context.Context) error {
	pid, err := (userUnits{}).MainPID(ctx)
	if err != nil || pid == 0 {
		return err
	}
	_, err = manager(ctx, systemctl, "--user", "stop", Unit)
	return err
}

// manager runs systemctl or systemd-run against the account's user manager.
func manager(ctx context.Context, program string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, program, args...) // #nosec G204 -- fixed programs; the unit's argv is the kit's live.py and its flags
	cmd.Env = os.Environ()
	if os.Getenv("XDG_RUNTIME_DIR") == "" { // a shell with no login session: the manager's bus is in the runtime folder
		cmd.Env = append(cmd.Env, "XDG_RUNTIME_DIR=/run/user/"+strconv.Itoa(os.Getuid()))
	}
	var out, errs bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errs
	if err := cmd.Run(); err != nil {
		said := strings.TrimSpace(errs.String())
		verb := ""
		if len(args) > 0 {
			verb = " " + args[0]
		}
		return "", fmt.Errorf("%s%s: %w: %s", program, verb, err, said[:min(len(said), 300)])
	}
	return out.String(), nil
}
