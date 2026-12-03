package service

import (
	"testing"

	"frostline/api/wire"
)

// Any origin may look at a device's forwards (`net status`: a token's forward scope, an agent's Code Mode and MCP tools, an older
// client's forced command); the supervisor's own steps never come through the core from a restricted origin.
func TestForwardStepsAreNotARestrictedOriginsToRun(t *testing.T) {
	for _, c := range []struct {
		origin wire.Origin
		verb   string
		want   bool
	}{
		{wire.OriginServe, "_forward-agent", true},
		{wire.OriginServe, "_forward-ended", true},
		{wire.OriginMCP, "_forward-agent", true},
		{wire.OriginCodeMode, "_forward-ended", true},
		{wire.OriginSSHForced, "_forward-agent", true},
		{wire.OriginGated, "_forward-ended", true},
		{wire.OriginCLI, "_forward-agent", false},
		{wire.OriginServe, "net", false},
		{wire.OriginMCP, "net", false},
		{wire.OriginServe, "up", false},
	} {
		if got := forwardStepRefused(c.origin, c.verb); got != c.want {
			t.Errorf("%s %s: %v, want %v", c.origin, c.verb, got, c.want)
		}
	}
}
