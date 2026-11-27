package service

import (
	"testing"

	"frostline/api/wire"
)

// A token's forward scope lets serve make the read-only forward actions through the core; nothing else with a restricted origin
// reaches a forward, and `forward agent` never does (serve answers that stream itself).
func TestServedForwardReadsOnly(t *testing.T) {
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
		{wire.OriginMCP, `{"action":"ls"}`, false},
		{wire.OriginCodeMode, `{"action":"ls"}`, false},
		{wire.OriginSSHForced, `{"action":"ls"}`, false},
		{wire.OriginGated, `{"action":"ls"}`, false},
	} {
		if got := servedForwardRead(&wire.Call{Origin: c.origin, Args: []byte(c.args)}); got != c.want {
			t.Errorf("%s %s: %v, want %v", c.origin, c.args, got, c.want)
		}
	}
}
