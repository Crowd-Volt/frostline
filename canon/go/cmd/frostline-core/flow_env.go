package main

import (
	"errors"
	"maps"
	"slices"
	"strings"

	"frostline/api/wire"
)

var errFlowEnv = errors.New("flow environment values must use the typed secret field")

// flowEnvStdin formats wire-validated values for the legacy env-file parser.
// That parser removes a matching pair of quotes without interpreting escapes.
func flowEnvStdin(values map[string]string) (*strings.Reader, error) {
	if err := wire.ValidateFlowEnv(values); err != nil {
		return nil, err
	}
	var body strings.Builder
	for _, name := range slices.Sorted(maps.Keys(values)) {
		body.WriteString(name)
		body.WriteString("=\"")
		body.WriteString(values[name])
		body.WriteString("\"\n")
	}
	return strings.NewReader(body.String()), nil
}

var errLaunchSecretStdin = errors.New("launch secrets are only taken by up")
