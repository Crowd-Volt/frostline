//go:build !linux

package coderun

import (
	"context"
	"io"

	"frostline/codemode/brokercmd"
)

// Hidden answers the type check's compiler jail (brokercmd); the sandbox self-check runs on the Frostline machine.
func Hidden(_ context.Context, argv []string, _, errs io.Writer, kit string) (int, bool) {
	return brokercmd.Run(argv, errs, kit)
}
