//go:build linux

package serve

import (
	"context"
	"io"

	"frostline/api/wire"
)

// UnitHost is what the front gives the hidden commands of a member's user units and of the arbiter's root-side runs.
type UnitHost struct {
	Out, Err io.Writer
	Protect  func() error // makes the process non-dumpable
	Socket   string       // the member's core socket
	Kit      string
	Home     string
	Origin   wire.Origin // the caller's, from the front's markers: `_team-enroll` sends it to the core
	UID      int
}

// RunUnitCommand runs the hidden front verbs of the member's units: `_mcp-broker`, `_forward-broker`, `_serve-identity` and
// `_team-enroll ACTION VALUE`. ok is false for any other argv.
func RunUnitCommand(ctx context.Context, h *UnitHost, argv []string) (code int, ok bool) {
	switch {
	case len(argv) == 3 && argv[0] == "_team-enroll":
		return RunEnroll(ctx, h.Out, h.Err, h.Socket, h.Origin, argv[1], argv[2]), true
	case len(argv) != 1:
		return 0, false
	case argv[0] == "_mcp-broker":
		return RunMCPBroker(ctx, h.Err, h.Kit, h.Protect), true
	case argv[0] == "_forward-broker":
		return RunForwardBroker(ctx, h.Err, h.Kit, h.Protect), true
	case argv[0] == "_serve-identity":
		return RunIdentity(ctx, h.Out, h.Err, h.UID, h.Home), true
	}
	return 0, false
}
