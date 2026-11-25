package service

import (
	"errors"

	"frostline/api/wire"
	"frostline/schema"
)

var errLaunchSecrets = errors.New("launch secret references must match the typed launch_secrets field")

// CheckLaunchSecrets binds private inputs to the actual references in up.
func CheckLaunchSecrets(args Args, values map[string]string) error {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return errLaunchSecrets
	}
	up, ok := decoded.typed.(*schema.UpArgs)
	if !ok || up == nil || up.Secrets != nil {
		return errLaunchSecrets
	}
	names, err := schema.LaunchSecretNames(up)
	if err != nil {
		return err
	}
	if len(names) != len(values) {
		return errLaunchSecrets
	}
	if len(names) == 0 {
		return nil
	}
	if err := wire.ValidateLaunchSecrets(values); err != nil {
		return err
	}
	for name := range names {
		if _, ok := values[name]; !ok {
			return errLaunchSecrets
		}
	}
	return schema.CheckLaunchSecretEnv(up, values)
}

func hasLaunchSecretArgs(args Args) bool {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return false
	}
	up, ok := decoded.typed.(*schema.UpArgs)
	if !ok || up == nil {
		return false
	}
	for _, arg := range up.AppArg {
		if arg.Secret != nil {
			return true
		}
	}
	return false
}
