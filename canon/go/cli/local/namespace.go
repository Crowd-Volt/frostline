package local

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// StateDir is the account's state folder: FROSTLINE_STATE, else ~/.local/state/frostline. XDG_STATE_HOME is not asked: the
// installer and the core's unit name this folder by the account's home, and a shell that sets the variable alone would split the state.
func StateDir() string {
	if state := os.Getenv("FROSTLINE_STATE"); state != "" {
		return filepath.Clean(state)
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".local", "state", "frostline")
}

// LegacyClient is the kit's Python client, the entry of every verb the core does not serve.
func LegacyClient(kit string, argv []string) (path string, args []string) {
	return "/usr/bin/python3", append([]string{"-B", filepath.Join(kit, "stack", "tools", "frostline_client.py")}, argv...)
}

// namespaceState is the state folder's path inside the account's device namespace: every seal and cache key holds it.
const namespaceState = "/var/lib/frostline"

// InNamespace says how to run a Python verb the core does not serve when the account's core runs under the kit's launcher: inside
// the same namespace, so the verb sees the state at the path the core and the devices see (setup, doctor and the rest read and write
// the runtime there). It reports false for a box without the launcher. The holder is made first when it is not up.
func InNamespace(kit, state string, argv []string) (path string, args, env []string, ok bool) {
	launcher := filepath.Join(kit, "stack", "tools", "frostline_launch.py")
	unit, err := os.ReadFile("/etc/systemd/user/frostline-core.service")
	if err != nil || !strings.Contains(string(unit), "frostline_launch.py core") {
		return "", nil, nil, false
	}
	if exec.CommandContext(context.Background(), launcher, "up", "--state", state).Run() != nil { //nolint:gosec // the kit's own launcher
		return "", nil, nil, false
	}
	env = append(withoutSudo(os.Environ()), "FROSTLINE_HOME="+kit, "FROSTLINE_STATE="+namespaceState)
	python, client := LegacyClient(kit, argv)
	return launcher, append([]string{"enter", "--", python}, client...), env, true
}

// withoutSudo drops SUDO_* from an environment. The installer runs the account's `frostline setup` through `sudo -u`, so root's
// SUDO_UID=0 reached the runtime's helpers inside the namespace, which read it as the caller (killrun.py refused its own state folder
// and the installer's prewarm device could never be cleaned up). Nothing in the namespace runs through sudo.
func withoutSudo(env []string) []string {
	out := make([]string, 0, len(env))
	for _, kv := range env {
		if !strings.HasPrefix(kv, "SUDO_") {
			out = append(out, kv)
		}
	}
	return out
}
