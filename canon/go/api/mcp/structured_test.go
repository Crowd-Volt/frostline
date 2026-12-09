package mcp

import (
	"bytes"
	"os"
	"strings"
	"testing"

	"frostline/codemode"
)

func TestStructuredContentOnlyWithoutImagesAndOnANewEnoughProtocol(t *testing.T) {
	record := codemode.NewObject()
	record.SetBool("ok", true)
	image := codemode.NewObject()
	image.SetString("type", "image")
	plain, pictured := resultOf(record, nil, true).versioned(codemode.ToolExecute), resultOf(record, []*codemode.Record{image}, true)
	for _, tc := range []struct { //nolint:govet // a test table
		name     string
		result   toolResult
		protocol string
		want     bool
	}{
		{"no image, 2025-06-18", plain, "2025-06-18", true},
		{"no image, 2025-11-25", plain, "2025-11-25", true},
		{"no image, before initialize", plain, "", true},
		{"no image, 2025-03-26", plain, "2025-03-26", false},
		{"no image, 2024-11-05", plain, "2024-11-05", false},
		{"an image, 2025-11-25", pictured, "2025-11-25", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			wire := tc.result.wire(structured(tc.protocol))
			if _, sent := wire["structuredContent"]; sent != tc.want {
				t.Fatalf("structuredContent sent = %v, want %v", sent, tc.want)
			}
		})
	}
	if negotiated("1999-01-01") != protocols[0] || negotiated("2025-03-26") != "2025-03-26" {
		t.Fatal("negotiated")
	}
}

func TestEachToolHasItsOwnResultVersion(t *testing.T) {
	for _, tool := range append([]string{codemode.ToolExecute, codemode.ToolSearch}, codemode.MachineToolNames()...) {
		if _, ok := resultVersions[tool]; !ok {
			t.Errorf("%s has no result version", tool)
		}
	}
	if resultSchema(codemode.ToolSearch) != "frostline.search/1" {
		t.Fatal(resultSchema(codemode.ToolSearch))
	}
}

// The front sees the initialize it relays (a plain line, passed on byte for byte) and settles the box's protocol by the box's rule:
// its own answers then carry structuredContent exactly when the box's do.
func TestTheFrontKeepsTheProtocolItRelays(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	missingFile := `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"execute","arguments":{"file":"gone.ts"}}}` + "\n"
	for protocol, want := range map[string]bool{"2025-03-26": false, "2024-11-05": false, "2025-06-18": true, "2025-11-25": true} {
		t.Run(protocol, func(t *testing.T) {
			agent := &Server{Surface: surface, ClientFiles: true, ReadFile: func(string, int) ([]byte, error) { return nil, os.ErrNotExist }}
			initialize := `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"` + protocol + `"}}` + "\n"
			forward, answer, err := agent.ClientRequest(t.Context(), []byte(initialize))
			if err != nil || string(forward) != initialize || answer != nil {
				t.Fatalf("initialize was not passed on as it was: %q %q %v", forward, answer, err)
			}
			_, answer, err = agent.ClientRequest(t.Context(), []byte(missingFile))
			if err != nil || len(answer) == 0 {
				t.Fatalf("the refused file was not answered here: %q %v", answer, err)
			}
			if sent := strings.Contains(string(answer), `"structuredContent"`); sent != want {
				t.Fatalf("structuredContent sent = %v, want %v: %s", sent, want, answer)
			}
		})
	}
}

// The box: initialize settles the protocol, and a result of that session carries structuredContent only from 2025-06-18.
func TestTheBoxSendsStructuredContentByTheSessionsProtocol(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for protocol, want := range map[string]bool{"2025-03-26": false, "2025-06-18": true, "1999-01-01": true} {
		t.Run(protocol, func(t *testing.T) {
			s := &Server{Surface: surface}
			in := `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"` + protocol + `"}}` + "\n" +
				`{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"limit":0}}}` + "\n"
			var out bytes.Buffer
			if err := s.Serve(t.Context(), strings.NewReader(in), &out); err != nil {
				t.Fatal(err)
			}
			lines := strings.Split(strings.TrimSpace(out.String()), "\n")
			if len(lines) != 2 {
				t.Fatalf("replies %q", lines)
			}
			if sent := strings.Contains(lines[1], `"structuredContent"`); sent != want {
				t.Fatalf("structuredContent sent = %v, want %v: %s", sent, want, lines[1])
			}
		})
	}
}
