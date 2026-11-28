//go:build !linux

package main

import (
	"frostline/api/wire"
	"frostline/cli/rn"
)

// rnBoxCLI: there is no box here; rn on this machine runs through a context.
func (*frontend) rnBoxCLI(wire.DeviceID, bool) (rn.CLI, string) {
	return rn.CLI{}, "frostline rn runs through a context on this machine: use --context NAME"
}
