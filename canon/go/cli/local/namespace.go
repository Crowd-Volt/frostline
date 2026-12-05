package local

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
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

// InNamespace says how to run a Python verb the core does not serve: inside the account's device namespace, so the verb sees
// the state at the path the core and the devices see (setup, doctor and the rest read and write the runtime there). Every
// installed box is this one model; the holder is made first when it is not up, and the launcher says why when it cannot be.
// The namespace is the account's, so nothing here names its state folder from HOME: the namespace service knows it from the
// account's passwd entry. A FROSTLINE_STATE in the environment is passed on, and the service refuses it when it is another folder.
func InNamespace(kit string, argv []string) (path string, args, env []string) {
	launcher := filepath.Join(kit, "stack", "tools", "frostline_launch.py")
	var named []string
	if state := os.Getenv("FROSTLINE_STATE"); state != "" && filepath.Clean(state) != namespaceState {
		named = []string{"--state", filepath.Clean(state)}
	}
	_ = exec.CommandContext(context.Background(), launcher, append([]string{"up"}, named...)...).Run() //nolint:gosec,errcheck // `enter` below reports it
	// The person's own values are dropped, not shadowed: of two entries of one name Python reads the first.
	env = slices.DeleteFunc(os.Environ(), func(entry string) bool {
		return strings.HasPrefix(entry, "FROSTLINE_HOME=") || strings.HasPrefix(entry, "FROSTLINE_STATE=")
	})
	env = append(env, "FROSTLINE_HOME="+kit, "FROSTLINE_STATE="+namespaceState)
	python, client := LegacyClient(kit, argv)
	return launcher, append(append(append([]string{"enter"}, named...), "--", python), client...), env
}

// InstalledKit reads the installed kit's metadata files (render.Version).
type InstalledKit string

// ReadKitFile reads one file of the kit by its path inside it.
func (kit InstalledKit) ReadKitFile(ctx context.Context, path string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return os.ReadFile(filepath.Join(string(kit), path)) // #nosec G304 -- fixed installed metadata file names.
}
