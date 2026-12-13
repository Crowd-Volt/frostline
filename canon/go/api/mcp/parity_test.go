package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"testing"

	"frostline/codemode"
	"frostline/schema"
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
	if slices.Equal(argv, codemode.DeviceListCommand()) {
		return nil, 1, nil // the Python server listed no devices (devices_test.go proves the listing)
	}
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

func sessions(t *testing.T) (string, []session) {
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
	return dir, []session{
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
			call(1, "search", `{"query":"tap"}`), call(2, "search", `{"namespace":"frame","limit":2}`),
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
			call(18, "execute", `{"script":"x","dev_overlay":"/x"}`), call(19, "execute", `{"script":"x","--dev-overlay":"/x"}`),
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

func runGo(t *testing.T, s *session, version, dir string) ([]string, []invokeCall) {
	t.Helper()
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	invoker := &fakeInvoker{replies: append([]cannedReply(nil), s.replies...)}
	server := &Server{Surface: surface, Invoker: invoker, Version: version, ClientFiles: s.files == "client",
		Device: func() string { return s.device }, Folders: codemode.NewFolders(dir, nil, filepath.Join(filepath.Dir(dir), "no-home"))}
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

// goldenFile holds what frostline_mcp.serve answered for each scripted session, recorded before the Python server
// was deleted (FROSTLINE_RECORD_MCP_GOLDEN=1 with FROSTLINE_MCP_ORACLE naming the oracle.py of a tree that still has
// frostline_mcp.py). Temp paths read {DIR}; only the tools list, the fl.d.ts text and successful search pages are
// masked, because they follow the catalog and codemode checks them. One answer is Go's own, set by hand when execute({file})
// took the folders rule (codemode.Folders): files response 17, a ~ path outside the session's folders, is file-outside.
const goldenFile = "testdata/python-sessions.json"

type goldenSession struct {
	Responses []string     `json:"responses"`
	Calls     []invokeCall `json:"calls"`
}

type golden struct {
	Sessions map[string]goldenSession `json:"sessions"`
	Version  string                   `json:"version"`
}

// maskedIDs are the request ids whose responses carry catalog-dependent text, with the kind of mask each needs.
func maskedIDs(requests []string) map[string]string {
	ids := map[string]string{}
	for _, line := range requests {
		var request struct {
			ID     any `json:"id"`
			Params struct {
				URI  any    `json:"uri"`
				Name string `json:"name"`
			} `json:"params"`
			Method string `json:"method"`
		}
		if json.Unmarshal([]byte(line), &request) != nil || request.ID == nil {
			continue
		}
		key := canonical(request.ID)
		switch {
		case request.Method == "tools/list":
			ids[key] = "tools"
		case request.Method == "resources/read" && request.Params.URI == typesURI:
			ids[key] = "types"
		case request.Method == "tools/call" && request.Params.Name == "search":
			ids[key] = "search"
		}
	}
	return ids
}

// mask replaces only the catalog-dependent field of a response: the tools list, the fl.d.ts text, or the text of a
// successful search page. Envelopes, keys and error replies stay pinned.
func mask(response map[string]any, kind string) {
	result, ok := response["result"].(map[string]any)
	if !ok {
		return
	}
	switch kind {
	case "tools":
		if _, present := result["tools"]; present {
			result["tools"] = "{TOOLS}"
		}
	case "types":
		if contents, isList := result["contents"].([]any); isList && len(contents) == 1 {
			if content, isMap := contents[0].(map[string]any); isMap {
				content["text"] = "{FL.D.TS}"
			}
		}
	case "search":
		if result["isError"] == false {
			if blocks, isList := result["content"].([]any); isList && len(blocks) == 1 {
				if block, isMap := blocks[0].(map[string]any); isMap {
					block["text"] = "{SEARCH}"
				}
			}
		}
	}
}

// schemaSuffix is the "schema" key versioned() appends to a result record, rendered compact.
var schemaSuffix = regexp.MustCompile(`,"schema":"frostline\.([a-z]+)/1"}$`)

// checkStructured checks what the Python server never sent, a tool result's structuredContent and its record's "schema", and takes both
// out so that the rest of the response is compared with the golden: structuredContent is the text's object, schema included, and
// the schema names the called tool when it is one this server answers.
func checkStructured(t *testing.T, name string, requests, responses []string) []string {
	t.Helper()
	tools := map[string]string{}
	for _, line := range requests {
		var request struct {
			ID     any `json:"id"`
			Params struct {
				Name string `json:"name"`
			} `json:"params"`
		}
		if json.Unmarshal([]byte(line), &request) == nil && request.ID != nil {
			tools[canonical(request.ID)] = request.Params.Name
		}
	}
	known := append([]string{codemode.ToolExecute, codemode.ToolSearch}, codemode.MachineToolNames()...)
	out := make([]string, 0, len(responses))
	for i, text := range responses {
		var response map[string]any
		_ = json.Unmarshal([]byte(text), &response)
		result, _ := response["result"].(map[string]any)
		content, _ := result["content"].([]any)
		if len(content) == 0 {
			out = append(out, text)
			continue
		}
		block, _ := content[0].(map[string]any)
		record, _ := block["text"].(string)
		var parsed any
		if len(content) > 1 { // images: no structuredContent, or a client that prefers it loses them
			if _, sent := result["structuredContent"]; sent {
				t.Errorf("%s response %d: structuredContent beside %d image blocks", name, i, len(content)-1)
			}
		} else if json.Unmarshal([]byte(record), &parsed) != nil || !reflect.DeepEqual(parsed, result["structuredContent"]) {
			t.Errorf("%s response %d: structuredContent %v is not the text's record %s", name, i, result["structuredContent"], clip(record, 300))
		}
		tool, wantSchema := tools[canonical(response["id"])], ""
		if slices.Contains(known, tool) {
			wantSchema = tool
		}
		gotSchema := ""
		if match := schemaSuffix.FindStringSubmatch(record); len(match) == 2 {
			gotSchema = match[1]
		}
		if gotSchema != wantSchema {
			t.Errorf("%s response %d: tool %q, record %s", name, i, tool, clip(record, 300))
		}
		block["text"] = schemaSuffix.ReplaceAllString(record, "}")
		delete(result, "structuredContent")
		out = append(out, canonical(response))
	}
	return out
}

// normalize masks catalog-dependent results and replaces the session's temp folder.
func normalize(responses []string, calls []invokeCall, requests []string, dir string) ([]string, []invokeCall) {
	masked := maskedIDs(requests)
	out := make([]string, 0, len(responses))
	for _, text := range responses {
		response := map[string]any{}
		if json.Unmarshal([]byte(text), &response) == nil && response != nil {
			if kind, ok := masked[canonical(response["id"])]; ok {
				mask(response, kind)
			}
			text = canonical(response)
		}
		text = strings.ReplaceAll(text, schema.AgentSkillVersion(), "{SKILL_VERSION}") // changes with every edit of SKILL.md
		out = append(out, strings.ReplaceAll(text, dir, "{DIR}"))
	}
	normalized := make([]invokeCall, 0, len(calls))
	for _, call := range calls {
		argv := make([]string, 0, len(call.Argv))
		for _, arg := range call.Argv {
			argv = append(argv, strings.ReplaceAll(arg, dir, "{DIR}"))
		}
		normalized = append(normalized, invokeCall{Argv: argv, Stdin: call.Stdin})
	}
	return out, normalized
}

// recordGolden runs the Python oracle (FROSTLINE_MCP_ORACLE) over every session and writes the golden.
func recordGolden(t *testing.T, dir string, all []session) golden {
	t.Helper()
	oracle := os.Getenv("FROSTLINE_MCP_ORACLE")
	if oracle == "" {
		t.Fatal("recording needs FROSTLINE_MCP_ORACLE: the oracle.py of a tree that still has frostline_mcp.py")
	}
	recorded := golden{Sessions: map[string]goldenSession{}}
	for i := range all {
		s := &all[i]
		files := s.files
		if files == "" {
			files = "local"
		}
		spec, err := json.Marshal(map[string]any{"requests": s.requests, "replies": s.replies, "files": files, "device": s.device})
		if err != nil {
			t.Fatal(err)
		}
		command := exec.CommandContext(t.Context(), "python3", "-B", oracle) // #nosec G204 -- test oracle
		command.Stdin = bytes.NewReader(spec)
		out, err := command.Output()
		if err != nil {
			t.Fatalf("oracle: %v", err)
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
		responses, calls := normalize(responses, result.Calls, s.requests, dir)
		recorded.Sessions[s.name] = goldenSession{Responses: responses, Calls: calls}
		recorded.Version = result.Version
	}
	data, err := json.MarshalIndent(recorded, "", " ")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(goldenFile, append(data, '\n'), 0o600); err != nil {
		t.Fatal(err)
	}
	return recorded
}

// TestPythonParity runs the scripted MCP sessions through the Go server with a fake CLI and compares every response
// and every CLI call (argv and stdin) with what frostline_mcp.serve did for the same session.
func TestPythonParity(t *testing.T) {
	dir, all := sessions(t)
	var want golden
	if os.Getenv("FROSTLINE_RECORD_MCP_GOLDEN") == "1" {
		want = recordGolden(t, dir, all)
	} else {
		data, err := os.ReadFile(goldenFile)
		if err != nil {
			t.Fatal(err)
		}
		if err := json.Unmarshal(data, &want); err != nil {
			t.Fatal(err)
		}
	}
	if len(want.Sessions) != len(all) {
		t.Fatalf("golden has %d sessions, the test %d", len(want.Sessions), len(all))
	}
	for i := range all {
		s := &all[i]
		expected, ok := want.Sessions[s.name]
		if !ok {
			t.Fatalf("golden lacks session %s", s.name)
		}
		got, gotCalls := runGo(t, s, want.Version, dir)
		got = checkStructured(t, s.name, s.requests, got)
		got, gotCalls = normalize(got, gotCalls, s.requests, dir)
		if len(got) != len(expected.Responses) {
			t.Errorf("%s: %d responses, Python %d", s.name, len(got), len(expected.Responses))
		}
		for i := range min(len(got), len(expected.Responses)) {
			if got[i] != expected.Responses[i] {
				t.Errorf("%s response %d:\n go: %s\n py: %s", s.name, i, clip(got[i], 600), clip(expected.Responses[i], 600))
			}
		}
		if len(gotCalls)+len(expected.Calls) > 0 && !reflect.DeepEqual(gotCalls, expected.Calls) {
			a, _ := json.Marshal(gotCalls)
			b, _ := json.Marshal(expected.Calls)
			t.Errorf("%s calls:\n go: %s\n py: %s", s.name, a, b)
		}
	}
}
