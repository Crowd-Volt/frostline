package brokercmd

import (
	"context"
	"os"

	"frostline/codemode/typecheck"
)

// Prepare starts warm's checker on kit's surface ahead of a session's first check, holding one of the account's checker
// places while it compiles: its first compile is a check's, and counts as one.
func Prepare(ctx context.Context, kit string, warm *typecheck.Warm) error {
	surface, err := Surface(kit)
	if err != nil {
		return err
	}
	release, err := takePlace(ctx, os.Getenv("XDG_RUNTIME_DIR"), placeWait)
	if err != nil {
		return err
	}
	defer release()
	return warm.Prepare(ctx, surface)
}
