//go:build linux

package coderun

import (
	"context"
	"fmt"
	"io"
	"os"

	"frostline/codemode/brokercmd"
	"frostline/codemode/runjson"
)

// SandboxCheckCommand is `_sandbox-check`: doctor's Code Mode row (SandboxCheck) as one JSON line.
const SandboxCheckCommand = "_sandbox-check"

// Hidden answers the front's private Code Mode commands for the kit the front belongs to: doctor's sandbox self-check, which
// runs one fixed script in the contained worker as the caller, and the type check's compiler jail (brokercmd). Its exit status
// and true; false for any other argv.
func Hidden(ctx context.Context, argv []string, out, errs io.Writer, kit string) (int, bool) {
	if len(argv) != 1 || argv[0] != SandboxCheckCommand {
		return brokercmd.Run(argv, errs, kit)
	}
	self, err := os.Executable()
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline:", err)
		return 125, true
	}
	_, _ = fmt.Fprintln(out, string(runjson.Encode(SandboxCheck(ctx, kit, self))))
	return 0, true
}
