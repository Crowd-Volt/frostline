package schema

import (
	"errors"
	"strings"

	"frostline/domain/lazyre"
)

var launchEnvName = lazyre.New(`^[A-Za-z_][A-Za-z0-9_]*$`)

// loaderEnvPrefix is mldr's reserved variable prefix, case-sensitive like its strncmp; exec --env refuses it too.
const loaderEnvPrefix = "__mldr_"

// LaunchSecretNames returns the distinct references from a typed up call.
func LaunchSecretNames(up *UpArgs) (map[string]struct{}, error) {
	names := make(map[string]struct{})
	for _, arg := range up.AppArg {
		if arg.Secret != nil {
			if *arg.Secret == "" {
				return nil, errors.New("empty launch secret reference")
			}
			names[*arg.Secret] = struct{}{}
		}
	}
	for _, spec := range up.SecretEnv {
		variable, name, ok := strings.Cut(spec, "=")
		if !ok || !launchEnvName.MatchString(variable) || name == "" {
			return nil, errors.New("--secret-env requires VAR=NAME")
		}
		if strings.HasPrefix(variable, loaderEnvPrefix) {
			return nil, errors.New("--secret-env " + variable + " is reserved: the runner sets __mldr_* for the device")
		}
		names[name] = struct{}{}
	}
	return names, nil
}

// CheckLaunchSecretEnv rejects characters the launcher cannot put in its environment handoff.
func CheckLaunchSecretEnv(up *UpArgs, values map[string]string) error {
	for _, spec := range up.SecretEnv {
		_, name, _ := strings.Cut(spec, "=")
		if strings.ContainsAny(values[name], "\t\n\r") {
			return errors.New("--secret-env values cannot contain tabs or line breaks")
		}
	}
	return nil
}
