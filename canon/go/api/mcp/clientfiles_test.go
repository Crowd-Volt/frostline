package mcp

import (
	"bufio"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"frostline/cli/codemode"
)

func TestClientRequestSendsACheckFileAsText(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	// ClientFiles set: this end reads the file whatever the field says.
	agent := &Server{Surface: surface, ClientFiles: true, ReadFile: func(path string, _ int) ([]byte, error) {
		if path == "checks/login.ts" {
			return []byte("return 1 < 2"), nil
		}
		return nil, os.ErrNotExist
	}}
	call := func(id int, arguments string) string {
		return `{"jsonrpc":"2.0","id":` + string(rune('0'+id)) + `,"method":"tools/call","params":{"name":"execute","arguments":` + arguments + `}}`
	}

	for _, same := range []string{"not json\n", `{"jsonrpc":"2.0", "id":1,"method":"tools/list"}` + "\n", call(2, `{"script":"return 1"}`) + "\n",
		`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search","arguments":{"file":"x"}}}`} {
		forward, answer, ferr := agent.ClientRequest([]byte(same))
		if ferr != nil || string(forward) != same || len(answer) != 0 {
			t.Errorf("%q went on as %q, answered %q (%v)", same, forward, answer, ferr)
		}
	}

	forward, answer, err := agent.ClientRequest([]byte(call(4, `{"file":"checks/login.ts","device":"d1"}`) + "\n"))
	if err != nil || len(answer) != 0 || !strings.HasSuffix(string(forward), "\n") {
		t.Fatalf("forward %q answer %q: %v", forward, answer, err)
	}
	var sent struct {
		Params struct{ Arguments map[string]string }
		ID     int
	}
	if err = json.Unmarshal(forward, &sent); err != nil {
		t.Fatal(err)
	}
	got := sent.Params.Arguments
	if sent.ID != 4 || len(got) != 4 || got["script"] != "return 1 < 2" || got["lang"] != "ts" || got["source"] != "login.ts" || got["device"] != "d1" {
		t.Fatalf("sent %s", forward)
	}

	for name, arguments := range map[string]string{"file-not-found": `{"file":"checks/gone.ts"}`, "usage": `{"file":"checks/login.ts","script":"x"}`} {
		forward, answer, err = agent.ClientRequest([]byte(call(5, arguments)))
		if err != nil || len(forward) != 0 || !strings.Contains(string(answer), `\"error\":\"`+name+`\"`) || !strings.Contains(string(answer), `"isError":true`) {
			t.Errorf("%s: forward %q answer %q (%v)", arguments, forward, answer, err)
		}
	}

	// A batch goes on as one request a line; the call this end answers is not sent.
	batch := "[" + call(6, `{"file":"checks/gone.ts"}`) + `,{"jsonrpc":"2.0","id":7,"method":"ping"}]`
	forward, answer, err = agent.ClientRequest([]byte(batch))
	if err != nil || strings.Count(string(forward), "\n") != 1 || !strings.Contains(string(forward), `"ping"`) || !strings.Contains(string(answer), `"id":6`) {
		t.Fatalf("batch: forward %q answer %q (%v)", forward, answer, err)
	}
}

// The laptop holds no more of a line than the box would: a longer one is answered here, and the next one still arrives.
func TestReadClientRequestBoundsALine(t *testing.T) {
	reader := bufio.NewReaderSize(strings.NewReader(strings.Repeat("x", maxLineBytes+10)+"\n{\"id\":1}\n"), 4096)
	line, answer, err := ReadClientRequest(reader)
	if err != nil || len(line) != 0 || !strings.Contains(string(answer), `"parse error"`) || !strings.HasSuffix(string(answer), "\n") {
		t.Fatalf("line of %d, answer %q: %v", len(line), answer, err)
	}
	line, answer, err = ReadClientRequest(reader)
	if err != nil || string(line) != "{\"id\":1}\n" || len(answer) != 0 {
		t.Fatalf("next line %q, answer %q: %v", line, answer, err)
	}
}
