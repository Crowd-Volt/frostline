//go:build linux

package run

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// The broker refuses a dev overlay's inputs before any call (test_dev_overlay): an app that is a flag, an option it does not
// take, and a private op. MCP execute's own argument check is canon/go/api/mcp's.
func TestTheBrokerRefusesOverlayInputsBeforeDispatch(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	for _, c := range []struct{ request, error string }{
		{`{"op": "up", "args": {"app": "--dev-overlay"}}`, "an added app by its name"},
		{`{"op": "up", "args": {"app": "--dev-overlay=/unused"}}`, "an added app by its name"},
		{`{"op": "up", "args": {"app": "Example", "dev_overlay": "/unused"}}`, "d.up does not take dev_overlay"},
		{`{"op": "_supervise", "args": {}}`, "not allowed"},
	} {
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "overlay-fixture"})
		if err != nil {
			t.Fatal(err)
		}
		reply := mcpHandle(t, b, c.request)
		text, _ := json.Marshal(reply)
		if reply["ok"] != false || !strings.Contains(string(text), c.error) {
			t.Errorf("%s: %s", c.request, text)
		}
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("calls %q", made)
	}
}
