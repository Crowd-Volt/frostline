package service

import (
	"encoding/json"
	"errors"
	"testing"
)

// The core's decoders answer forward ls and forward address (what a token's forward scope asks), and nothing else of forward.
func TestTheCoreDecodesOnlyForwardReads(t *testing.T) {
	decode := SchemaDecoders(catalog(t))["forward"]
	if decode == nil {
		t.Fatal("the core has no decoder for forward: forward ls through a context is \"not available through the service\"")
	}
	for _, ok := range []string{`{"action":"ls"}`, `{"action":"address","id":"8081"}`, `{"action":"address","id":null,"port":null,"localhost":false}`} {
		if _, err := decode(json.RawMessage(ok)); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{`{"action":"agent","id":"x","port":1}`, `{"action":"ended","id":"x"}`, `{}`, `{"action":"add"}`,
		`{"action":"ls","port":8081}`, `{"action":"ls","localhost":true}`, `{"action":"address","why":"x"}`, `{"action":"ls","id":"8081"}`,
		`{"action":"agent","Action":"ls"}`, `{"action":"ls","action":"agent"}`, `{"action":"LS"}`} {
		if _, err := decode(json.RawMessage(bad)); !errors.Is(err, ErrArgs) {
			t.Errorf("%s decoded: %v", bad, err)
		}
	}
}
