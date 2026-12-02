package serve

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"time"
)

// RunIdentity is the hidden front verb `_serve-identity`, which `team.add` runs as the member (through the arbiter): it makes the
// member's serve directories and TLS identity the way a serve start would and prints {"pin":"<64 hex>"}, so an invite can carry the
// pin before the serve has ever started and the first start finds exactly this identity. Root has no serve of its own: refused.
// Its result is the process's exit code.
func RunIdentity(ctx context.Context, out, errs io.Writer, uid int, home string) int {
	if uid == 0 {
		_, _ = fmt.Fprintln(errs, "frostline: the serve identity belongs to a member's own account, not root")
		return 2
	}
	if home == "" {
		_, _ = fmt.Fprintln(errs, "frostline: cannot find this account's home directory")
		return 2
	}
	pin, err := DefaultDirs(home).Identity(ctx, time.Now())
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline:", err)
		return 1
	}
	if err = json.NewEncoder(out).Encode(map[string]string{"pin": hex.EncodeToString(pin[:])}); err != nil {
		return 1
	}
	return 0
}
