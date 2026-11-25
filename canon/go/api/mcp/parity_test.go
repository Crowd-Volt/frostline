package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"

	"frostline/cli/codemode"
)

type cannedReply struct {
	Stdout  string `json:"stdout"`
	Code    int    `json:"code"`
	Timeout bool   `json:"timeout,omitempty"`
}

type invokeCall struct {
	Stdin *string  `json:"stdin"`
	Argv  []string `json:"argv"`
}

type fakeInvoker struct {
	replies []cannedReply
	calls   []invokeCall
}

func (f *fakeInvoker) Invoke(_ context.Context, argv []string, stdin []byte) ([]byte, int, error) {
	call := invokeCall{Argv: append([]string(nil), argv...)}
	if stdin != nil {
		text := string(stdin)
		call.Stdin = &text
	}
	f.calls = append(f.calls, call)
	reply := cannedReply{Code: 1}
	if len(f.replies) > 0 {
		reply, f.replies = f.replies[0], f.replies[1:]
	}
	if reply.Timeout {
		return nil, 0, ErrInvokeTimeout
	}
	return []byte(reply.Stdout), reply.Code, nil
}

type session struct {
	name     string
	device   string
	files    string
	requests []string
	replies  []cannedReply
}

func call(id int, tool string, args string) string {
	return `{"jsonrpc":"2.0","id":` + itoa(id) + `,"method":"tools/call","params":{"name":"` + tool + `","arguments":` + args + `}}`
}

func itoa(n int) string {
	data, _ := json.Marshal(n)
	return string(data)
}

func sessions(t *testing.T) []session {
	t.Helper()
	dir := t.TempDir()
	write := func(name, text string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	good := write("check.ts", "await d.look()\n")
	empty := write("empty.js", "  \n")
	binary := write("bin.js", "\xff\xfe")
	large := write("large.ts", strings.Repeat("x", 65537))
	flow := write("flow.yaml", "appId: x\n---\n- launchApp\n")
	text := write("notes.txt", "hi")
	hidden := write(".ts", "x")
	fifo := filepath.Join(dir, "pipe.ts")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	folder := filepath.Join(dir, "folder.ts")
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(dir, "link.ts")
	if err := os.Symlink(good, link); err != nil {
		t.Fatal(err)
	}
	locked := write("locked.ts", "x")
	if err := os.Chmod(locked, 0); err != nil {
		t.Fatal(err)
	}
	quote := func(s string) string { data, _ := json.Marshal(s); return string(data) }
	runOK := `{"ok": true, "result": 1.0, "trace": [], "_images": [{"type": "image", "data": "AAAA", "mimeType": "image/png"}], "next": "d.look()"}`
	return []session{
		{name: "protocol", requests: []string{
			`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}`,
			`{"jsonrpc":"2.0","id":"a","method":"initialize","params":{"protocolVersion":"1999-01-01"}}`,
			`{"jsonrpc":"2.0","method":"notifications/initialized"}`,
			`{"jsonrpc":"2.0","id":2,"method":"ping"}`,
			`{"jsonrpc":"2.0","id":3,"method":"resources/list"}`,
			`{"jsonrpc":"2.0","id":4,"method":"resources/templates/list"}`,
			`{"jsonrpc":"2.0","id":5,"method":"resources/read","params":{"uri":"frostline://run/fl.d.ts"}}`,
			`{"jsonrpc":"2.0","id":6,"method":"tools/list"}`,
			`{"jsonrpc":"2.0","id":7,"method":"nope"}`,
			`{"jsonrpc":"2.0","id":8,"method":"ping","params":[1]}`,
			`not json`, ``, `[1, {"jsonrpc":"2.0","id":9,"method":"ping"}]`, `{"jsonrpc":"2.0","id":11,"method":"ping"}}`,
			`{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"search","arguments":[1]}}`,
		}},
		{name: "search", requests: []string{
			call(1, "search", `{"query":"tap"}`), call(2, "search", `{"namespace":"motion","limit":2}`),
			call(3, "search", `{"limit":0}`), call(4, "search", `{"bogus":1}`), call(5, "nope", `{}`),
			`{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"search"}}`,
		}},
		{name: "execute", device: "sim-1", requests: []string{
			call(1, "execute", `{"script":"return 1"}`),
			call(2, "execute", `{"script":"return 1","device":"other","timeout":30,"wait":0,"out_tokens":512,"lang":"ts"}`),
			call(3, "execute", `{"script":"x"}`), call(4, "execute", `{"script":"x"}`), call(5, "execute", `{"script":"x"}`),
			call(6, "execute", `{"script":"x"}`),
			call(7, "execute", `{"script":"  "}`), call(8, "execute", `{}`), call(9, "execute", `{"script":"x","device":5}`),
			call(10, "execute", `{"script":"x","device":"auto"}`), call(11, "execute", `{"script":"x","device":"bad!"}`),
			call(12, "execute", `{"script":"x","timeout":0.1}`), call(13, "execute", `{"script":"x","out_tokens":300.5}`),
			call(14, "execute", `{"script":"x","lang":"py"}`), call(15, "execute", `{"script":"x","timeout":true}`),
			call(16, "execute", `{"script":"x","source":"a.ts"}`), call(17, "execute", `{"script":"x","timeout":1e1}`),
		}, replies: []cannedReply{
			{Stdout: "noise\n" + runOK, Code: 0}, {Stdout: `{"ok": true}`, Code: 0},
			{Stdout: `{"ok": true, "message": "caf\u00e9"}`, Code: 1}, {Stdout: "not json", Code: 0}, {Stdout: `[1]`, Code: 0},
			{Timeout: true}, {Stdout: `{"ok": true}`}, {Stdout: `{"ok": true}`},
		}},
		{name: "files", requests: []string{
			call(1, "execute", `{"file":`+quote(good)+`}`), call(2, "execute", `{"file":`+quote(flow)+`,"timeout":5}`),
			call(3, "execute", `{"file":`+quote(empty)+`}`), call(4, "execute", `{"file":`+quote(binary)+`}`),
			call(5, "execute", `{"file":`+quote(large)+`}`), call(6, "execute", `{"file":`+quote(text)+`}`),
			call(7, "execute", `{"file":`+quote(filepath.Join(dir, "missing.ts"))+`}`), call(8, "execute", `{"file":`+quote(dir+"/sub.ts/")+`}`),
			call(9, "execute", `{"file":`+quote(good)+`,"script":"x"}`), call(10, "execute", `{"file":""}`),
			call(11, "execute", `{"file":`+quote(hidden)+`}`), call(12, "execute", `{"file":`+quote(dir)+`}`),
			call(13, "execute", `{"file":`+quote(fifo)+`}`), call(14, "execute", `{"file":`+quote(folder)+`}`),
			call(15, "execute", `{"file":`+quote(link)+`}`), call(16, "execute", `{"file":`+quote(locked)+`}`),
			call(17, "execute", `{"file":"~/no-such-frostline-check.ts"}`),
		}, replies: []cannedReply{{Stdout: `{"ok": true}`}, {Stdout: `{"ok": true}`}, {Stdout: `{"ok": true}`}}},
		{name: "client-files", files: "client", requests: []string{
			call(1, "execute", `{"file":`+quote(good)+`}`), call(2, "execute", `{"script":"x","source":"a.ts","lang":"flow"}`),
			call(3, "execute", `{"script":"x","source":"a/b.ts"}`), call(4, "execute", `{"script":"x","source":null,"wait":-0}`),
			call(5, "execute", `{"script":"\u001f "}`),
		}, replies: []cannedReply{{Stdout: `{"ok": true}`}, {Stdout: `{"ok": true}`}}},
		{name: "artifacts", requests: []string{
			`{"jsonrpc":"2.0","id":1,"method":"resources/read","params":{"uri":"frostline://artifacts"}}`,
			`{"jsonrpc":"2.0","id":2,"method":"resources/read","params":{"uri":"frostline://artifacts?cursor=0123456789abcdef0123456789abcdef&limit=5"}}`,
			`{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"frostline://artifacts/0123456789abcdef0123456789abcdef?offset=0&length=10"}}`,
			`{"jsonrpc":"2.0","id":4,"method":"resources/read","params":{"uri":"frostline://artifacts/0123456789abcdef0123456789abcdef"}}`,
			`{"jsonrpc":"2.0","id":5,"method":"resources/read","params":{"uri":"frostline://artifacts?limit=5&limit=6"}}`,
			`{"jsonrpc":"2.0","id":6,"method":"resources/read","params":{"uri":"frostline://artifacts?limit=x"}}`,
			`{"jsonrpc":"2.0","id":7,"method":"resources/read","params":{"uri":"frostline://other"}}`,
			`{"jsonrpc":"2.0","id":8,"method":"resources/read","params":{"uri":"frostline://artifacts/zz"}}`,
			`{"jsonrpc":"2.0","id":9,"method":"resources/read","params":{"uri":"frostline://artifacts?limit"}}`,
			`{"jsonrpc":"2.0","id":10,"method":"resources/read","params":{"uri":5}}`,
			`{"jsonrpc":"2.0","id":11,"method":"resources/read","params":{"uri":"frostline://artifacts?a=1&b=2&c=3"}}`,
		}, replies: []cannedReply{
			{Stdout: `{"ok": true, "artifacts": [], "next": null}`}, {Stdout: `{"ok": true, "artifacts": [{"id": "x", "bytes": 1.5}], "next": "y"}`},
			{Stdout: `{"ok": true, "data_b64": "AAAA", "offset": 0}`}, {Stdout: `{"ok": false, "message": "no such artifact"}`, Code: 7},
		}},
	}
}

// canonical re-encodes a decoded JSON value with sorted keys, so two responses compare as strings.
func canonical(value any) string {
	data, err := json.Marshal(value)
	if err != nil {
		return "<unencodable>"
	}
	return string(data)
}

func runPython(t *testing.T, s *session) ([]string, []invokeCall, string) {
	t.Helper()
	files := s.files
	if files == "" {
		files = "local"
	}
	spec, _ := json.Marshal(map[string]any{"requests": s.requests, "replies": s.replies, "files": files, "device": s.device})
	command := exec.CommandContext(t.Context(), "python3", "-B", "oracle.py")
	command.Stdin = bytes.NewReader(spec)
	out, err := command.Output()
	if err != nil {
		var failure *exec.ExitError
		if errors.As(err, &failure) {
			t.Log(string(failure.Stderr))
		}
		t.Fatal(err)
	}
	var result struct {
		Version   string       `json:"version"`
		Responses []any        `json:"responses"`
		Calls     []invokeCall `json:"calls"`
	}
	if err := json.Unmarshal(out, &result); err != nil {
		t.Fatal(err)
	}
	responses := make([]string, 0, len(result.Responses))
	for _, response := range result.Responses {
		responses = append(responses, canonical(response))
	}
	return responses, result.Calls, result.Version
}

func runGo(t *testing.T, s *session, version string) ([]string, []invokeCall) {
	t.Helper()
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	invoker := &fakeInvoker{replies: append([]cannedReply(nil), s.replies...)}
	server := &Server{Surface: surface, Invoker: invoker, Version: version, ClientFiles: s.files == "client",
		Device: func() string { return s.device }}
	var out bytes.Buffer
	in := strings.NewReader(strings.Join(s.requests, "\n") + "\n")
	if err := server.Serve(t.Context(), in, &out); err != nil {
		t.Fatal(err)
	}
	responses := make([]string, 0, len(s.requests))
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		var value any
		if err := json.Unmarshal([]byte(line), &value); err != nil {
			t.Fatalf("%s: unparsable response %q", s.name, line)
		}
		responses = append(responses, canonical(value))
	}
	return responses, invoker.calls
}

// TestPythonParity runs scripted MCP sessions through frostline_mcp.serve and the Go server with the same fake CLI,
// and compares every response and every CLI call (argv and stdin) each would make.
func TestPythonParity(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	all := sessions(t)
	for i := range all {
		s := &all[i]
		want, wantCalls, version := runPython(t, s)
		got, gotCalls := runGo(t, s, version)
		if len(got) != len(want) {
			t.Errorf("%s: %d responses, Python %d", s.name, len(got), len(want))
		}
		for i := range min(len(got), len(want)) {
			if got[i] != want[i] {
				t.Errorf("%s response %d:\n go: %s\n py: %s", s.name, i, clip(got[i], 600), clip(want[i], 600))
			}
		}
		if len(gotCalls)+len(wantCalls) > 0 && !reflect.DeepEqual(gotCalls, wantCalls) {
			a, _ := json.Marshal(gotCalls)
			b, _ := json.Marshal(wantCalls)
			t.Errorf("%s calls:\n go: %s\n py: %s", s.name, a, b)
		}
	}
}
