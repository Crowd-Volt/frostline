package mcp

import (
	"bufio"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode"
)

func TestClientRequestSendsACheckFileAsText(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	// ClientFiles set: this end reads the file whatever the field says.
	folders, work := checkFolder(t)
	if err = os.MkdirAll(filepath.Join(work, "checks"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(work, "checks", "login.ts"), []byte("return 1 < 2"), 0o600); err != nil {
		t.Fatal(err)
	}
	agent := &Server{Surface: surface, ClientFiles: true, Folders: folders}
	call := func(id int, arguments string) string {
		return `{"jsonrpc":"2.0","id":` + string(rune('0'+id)) + `,"method":"tools/call","params":{"name":"execute","arguments":` + arguments + `}}`
	}

	for _, same := range []string{"not json\n", `{"jsonrpc":"2.0", "id":1,"method":"tools/list"}` + "\n", call(2, `{"script":"return 1"}`) + "\n",
		`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search","arguments":{"file":"x"}}}`} {
		forward, answer, ferr := agent.ClientRequest(t.Context(), []byte(same))
		if ferr != nil || string(forward) != same || len(answer) != 0 {
			t.Errorf("%q went on as %q, answered %q (%v)", same, forward, answer, ferr)
		}
	}

	forward, answer, err := agent.ClientRequest(t.Context(), []byte(call(4, `{"file":"checks/login.ts","device":"d1"}`)+"\n"))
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
		forward, answer, err = agent.ClientRequest(t.Context(), []byte(call(5, arguments)))
		if err != nil || len(forward) != 0 || !strings.Contains(string(answer), `\"error\":\"`+name+`\"`) || !strings.Contains(string(answer), `"isError":true`) {
			t.Errorf("%s: forward %q answer %q (%v)", arguments, forward, answer, err)
		}
	}

	// A batch goes on as one request a line; the call this end answers is not sent.
	batch := "[" + call(6, `{"file":"checks/gone.ts"}`) + `,{"jsonrpc":"2.0","id":7,"method":"ping"}]`
	forward, answer, err = agent.ClientRequest(t.Context(), []byte(batch))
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

// The tools that act on the agent's machine (rn, forward): the box lists them only behind a front that runs them, says so when
// one reaches it anyway, and the front answers them itself and never sends them on.
func TestMachineToolsAreListedBehindAFrontAndAnsweredThere(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	list := func(s *Server) string {
		result, _ := s.request(t.Context(), map[string]any{"id": json.Number("1"), "method": "tools/list"}).Result.(map[string]any)
		tools, _ := result["tools"].(json.RawMessage)
		return string(tools)
	}
	if got := list(&Server{Surface: surface}); strings.Contains(got, `"name":"rn"`) || strings.Contains(got, `"name":"net"`) {
		t.Errorf("a box without a front that runs them lists them: %s", got)
	}
	behind := list(&Server{Surface: surface, ClientFiles: true})
	for _, want := range []string{`"name":"execute"`, `"name":"search"`, `"name":"rn"`, `"name":"net"`, `"enum":["up","down","status","reload","devmenu","tree","renders"]`, `"required":["action"]`} {
		if !strings.Contains(behind, want) {
			t.Errorf("behind a front, tools/list lacks %s: %s", want, behind)
		}
	}
	box := (&Server{Surface: surface, ClientFiles: true}).callTool(t.Context(), "rn", map[string]any{"action": "up"})
	if !box.isError || box.record.Text("error") != "unsupported" || !strings.Contains(box.record.Text("message"), "update frostline on your machine") {
		t.Errorf("a machine tool that reaches the box: %s", box.text)
	}

	var ran []string
	agent := &Server{Surface: surface, ClientFiles: true, Machine: func(_ context.Context, tool string, arguments json.RawMessage) *codemode.Record {
		ran = append(ran, tool+" "+string(arguments))
		record := codemode.NewObject()
		record.SetBool("ok", true)
		record.SetString("cmd", tool)
		return record
	}}
	call := `{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"net","arguments":{"action":"status"}}}`
	forward, answer, ferr := agent.ClientRequest(t.Context(), []byte(call+"\n"))
	if ferr != nil || len(forward) != 0 || !strings.Contains(string(answer), `"id":8`) || !strings.Contains(string(answer), `\"cmd\":\"net\"`) || len(ran) != 1 || ran[0] != `net {"action":"status"}` {
		t.Fatalf("forward %q answer %q ran %v (%v)", forward, answer, ran, ferr)
	}
	// execute and search still go to the box, whatever else is in the batch.
	batch := "[" + call + `,{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"search","arguments":{"query":"rn"}}}]`
	forward, answer, ferr = agent.ClientRequest(t.Context(), []byte(batch))
	if ferr != nil || strings.Count(string(forward), "\n") != 1 || !strings.Contains(string(forward), `"search"`) || strings.Contains(string(forward), `"net"`) || !strings.Contains(string(answer), `"id":8`) {
		t.Fatalf("batch: forward %q answer %q (%v)", forward, answer, ferr)
	}
}

// checkFolder is an agent's working folder opened to its tools, under a home folder that does not hold it.
func checkFolder(t *testing.T) (*codemode.Folders, string) {
	t.Helper()
	top, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	home, work := filepath.Join(top, "home"), filepath.Join(top, "work")
	for _, dir := range []string{home, work} {
		if err := os.Mkdir(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	return codemode.NewFolders(work, nil, home), work
}
