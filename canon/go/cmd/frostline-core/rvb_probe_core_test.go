package main

// REVIEW-1684b-1686-1688 probe (Opus 5.5, 11-26). Copy into canon/go/cmd/frostline-core/. FAILS on c286febf4 and f0721ba41.

import (
	"os"
	"testing"

	"frostline/api/wire"
)

// Finding B1: root ruled that a forced-command key, an MCP child and Code Mode may not mint serve tokens. `_enroll mint`
// is a token one step removed: the member's own serve turns the code into a 90-day drive+install+forward token for anyone
// on the tailnet. The core gates `forward` by origin (server.go); it must gate `_enroll mint` the same way. The serve's own
// redeem (origin serve) must still work.
func TestRVBRestrictedOriginCannotMintAnInvite(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root is not a member")
	}
	b, name := enrollBox(t)
	for _, origin := range []wire.Origin{wire.OriginSSHForced, wire.OriginMCP, wire.OriginCodeMode, wire.OriginServe, wire.OriginGated} {
		c := call("_enroll", "", `{"action":"mint","value":"`+name+`"}`, nil)
		c.Reply, c.Origin = "typed", origin
		r := roundTrip(t, b.sock, c)
		if r.exit == nil || r.exit.Code == 0 {
			t.Errorf("_enroll mint from origin %q minted a code: %+v", origin, r.exit)
		}
	}
}
