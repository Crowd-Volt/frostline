package local

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/cli/arbiter"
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
func InNamespace(kit string, argv, environ []string) (path string, args, env []string) {
	launcher := filepath.Join(kit, "stack", "tools", "frostline_launch.py")
	var named []string
	if state := firstValue(environ, "FROSTLINE_STATE"); state != "" && filepath.Clean(state) != namespaceState {
		named = []string{"--state", filepath.Clean(state)}
	}
	namespaceUp(kit, named)
	// The person's own values are dropped, not shadowed: of two entries of one name Python reads the first.
	env = slices.DeleteFunc(slices.Clone(environ), func(entry string) bool {
		return strings.HasPrefix(entry, "FROSTLINE_HOME=") || strings.HasPrefix(entry, "FROSTLINE_STATE=")
	})
	env = append(env, "FROSTLINE_HOME="+kit, "FROSTLINE_STATE="+namespaceState)
	python, client := LegacyClient(kit, argv)
	return launcher, append(append(append([]string{"enter"}, named...), "--", python), client...), env
}

// firstValue is the value of name in environ, as getenv reads it: the first entry of that name.
func firstValue(environ []string, name string) string {
	for _, entry := range environ {
		if key, value, _ := strings.Cut(entry, "="); key == name {
			return value
		}
	}
	return ""
}

// namespaceRecord is the record the namespace service writes into the account's namespace (a read-only /etc/frostline that only
// root can write on the host): its uid is the caller's only inside that namespace (frostline_launch.inside_namespace).
const namespaceRecord = "/etc/frostline/userns.json"

// nsdSocket is the namespace service's socket ("" is arbiter.DefaultSocket); tests point it at their own.
var nsdSocket string

// namespaceUpWait bounds the ask: the service makes a namespace in well under a second; `enter` says why when it is not up.
const namespaceUpWait = 30 * time.Second

// namespaceUp asks the namespace service to make (or find) the account's namespace for kit, as `frostline_launch.py up` does,
// without starting Python for it (about 85 ms a verb, MEASURED on a lab 12-15). Inside the namespace there is nothing to ask. A
// failure is not reported here: `enter`, which runs next, says why the namespace is not there.
func namespaceUp(kit string, named []string) {
	if raw, err := os.ReadFile(namespaceRecord); err == nil {
		var record struct {
			UID *int `json:"uid"`
		}
		if json.Unmarshal(raw, &record) == nil && record.UID != nil && *record.UID == os.Getuid() {
			return
		}
	}
	fields := arbiter.Fields{"kit": arbiter.String(kit)}
	if len(named) == 2 {
		fields["state"] = arbiter.String(named[1])
	}
	ctx, cancel := context.WithTimeout(context.Background(), namespaceUpWait)
	defer cancel()
	reply, _ := (&arbiter.Client{Socket: nsdSocket}).Call(ctx, "ns.up", fields) //nolint:errcheck // `enter` reports a namespace that is not up
	reply.Close()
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

// KitAssetPath names one file of the kit on disk when it is a regular file, not a final link (render.KitAssets).
func (kit InstalledKit) KitAssetPath(ctx context.Context, rel string) (string, bool) {
	path, err := filepath.Abs(filepath.Join(string(kit), filepath.Clean("/"+rel)))
	if err != nil || ctx.Err() != nil {
		return "", false
	}
	info, err := os.Lstat(path)
	if err != nil {
		return "", false
	}
	return path, info.Mode().IsRegular()
}
