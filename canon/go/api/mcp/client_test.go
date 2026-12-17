package mcp

import (
	"context"
	"strings"
	"testing"

	"frostline/codemode"
	agentsession "frostline/session"
)

type nothing struct{}

func (nothing) Invoke(context.Context, []string, []byte) ([]byte, int, error) {
	return []byte(`{"ok":true}`), 0, nil
}

// The client an initialize names reaches the run that marks the session used (BeforeRun), cut to printable text; a client that
// names nothing hands none.
func TestTheClientAnInitializeNamesReachesTheSessionsFirstRun(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		params string
		want   agentsession.Client
		named  bool
	}{
		{`{"protocolVersion":"2025-06-18","clientInfo":{"name":"claude-code\u0007","version":"2.1.3"}}`, agentsession.Client{Name: "claude-code", Version: "2.1.3"}, true},
		{`{"protocolVersion":"2025-06-18","clientInfo":{"name":"` + strings.Repeat("x", 100) + `"}}`, agentsession.Client{Name: strings.Repeat("x", 64)}, true},
		{`{"protocolVersion":"2025-06-18"}`, agentsession.Client{}, false},
		{`{"protocolVersion":"2025-06-18","clientInfo":{"name":7}}`, agentsession.Client{}, false},
	} {
		var got agentsession.Client
		var named bool
		server := &Server{Surface: surface, Invoker: nothing{}, Device: func() string { return "a-1" },
			BeforeRun: func(ctx context.Context) error { got, named = agentsession.ClientOf(ctx); return nil }}
		for _, line := range []string{`{"jsonrpc":"2.0","id":1,"method":"initialize","params":` + tc.params + `}`,
			call(2, codemode.ToolExecute, `{"script":"return 1"}`)} {
			var out strings.Builder
			if err := server.handleLine(t.Context(), []byte(line), &out); err != nil {
				t.Fatal(err)
			}
		}
		if got != tc.want || named != tc.named {
			t.Errorf("%s: BeforeRun saw %+v (named %v), want %+v", tc.params, got, named, tc.want)
		}
	}
}
