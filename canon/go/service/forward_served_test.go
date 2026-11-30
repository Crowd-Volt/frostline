package service

import (
	"testing"

	"frostline/api/wire"
)

// Any origin may look at a device's forwards (a token's forward scope, an agent's Code Mode and MCP tools, an older client's forced
// command); nothing else with a restricted origin reaches a forward, and `forward agent` never does (serve answers that stream itself).
func TestForwardLooksOnly(t *testing.T) {
	for _, c := range []struct {
		origin wire.Origin
		args   string
		want   bool
	}{
		{wire.OriginServe, `{"action":"ls"}`, true},
		{wire.OriginServe, `{"action":"address","id":null}`, true},
		{wire.OriginServe, `{"action":"ended"}`, false},
		{wire.OriginServe, `{"action":"agent","id":"x","port":1}`, false},
		{wire.OriginServe, `{"action":"add"}`, false},
		{wire.OriginServe, `{}`, false},
		{wire.OriginServe, `{"action":"agent","Action":"ls"}`, false},
		{wire.OriginServe, `{"Action":"ls"}`, false},
		{wire.OriginServe, `not json`, false},
		{wire.OriginMCP, `{"action":"ls"}`, true},
		{wire.OriginCodeMode, `{"action":"ls"}`, true},
		{wire.OriginSSHForced, `{"action":"ls"}`, true},
		{wire.OriginCodeMode, `{"action":"address"}`, true},
		{wire.OriginMCP, `{"action":"agent","id":"x","port":1}`, false},
		{wire.OriginSSHForced, `{"action":"ended"}`, false},
		{wire.OriginGated, `{"action":"ls"}`, true},
	} {
		if got := forwardLook(&wire.Call{Origin: c.origin, Args: []byte(c.args)}); got != c.want {
			t.Errorf("%s %s: %v, want %v", c.origin, c.args, got, c.want)
		}
	}
}
