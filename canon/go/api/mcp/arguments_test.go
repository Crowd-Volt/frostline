package mcp

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/codemode"
)

// A wrong argument is named, with the right one: an agent whose client does not print the schema can put it right in one call.
func TestAWrongArgumentIsNamedWithTheRightOne(t *testing.T) {
	execute := []string{"script", "file", "lang", "device", "timeout", "wait", "out_tokens"}
	for _, c := range []struct{ tool, key, want string }{
		{"execute", "body", `"body" is not an argument of execute: the text of the script goes into script`},
		{"execute", "scrpt", `"scrpt" is not an argument of execute: the text of the script goes into script`},
		{"execute", "path", `"path" is not an argument of execute: did you mean file?`},
		{"execute", "timeuot", `"timeuot" is not an argument of execute: did you mean timeout?`},
		{"execute", "retries", `"retries" is not an argument of execute: it takes script, file, lang, device, timeout, wait, out_tokens`},
	} {
		if got := wrongArgument(c.tool, c.key, execute); got != c.want {
			t.Errorf("%s: %s", c.key, got)
		}
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for tool, words := range otherWords {
		allowed, _ := surface.MCPToolArguments(tool)
		for word, right := range words {
			if slices.Contains(allowed, word) || !slices.Contains(allowed, right) {
				t.Errorf("%s: %s stands for %s, and the tool takes %v", tool, word, right, allowed)
			}
		}
	}
}

// Other tools that run a script call it code, and an agent that types so means the script. Two scripts in one call are no guess of ours.
func TestExecuteTakesCodeForScript(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	folders, work := checkFolder(t)
	if err := os.WriteFile(filepath.Join(work, "check.js"), []byte("return 2"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		args          map[string]any
		name, refused string
	}{
		{name: "code", args: map[string]any{"code": "return 1", "device": "d1"}},
		{name: "both, the same", args: map[string]any{"code": "return 1", "script": "return 1"}},
		{name: "both, and they differ", args: map[string]any{"code": "return 1", "script": "return 2"}, refused: "execute got script and code, and they differ: give one of them, script"},
		{name: "two that are no texts", args: map[string]any{"code": []any{"x"}, "script": []any{"x"}}, refused: "execute needs a non-empty script or a file"},
		{name: "code and a file", args: map[string]any{"code": "return 1", "file": "check.js"}, refused: "execute takes script or file, not both"},
	} {
		invoker := &fakeInvoker{}
		server := &Server{Surface: surface, Invoker: invoker, Folders: folders}
		got := server.callTool(t.Context(), codemode.ToolExecute, tc.args)
		if _, kept := tc.args["code"]; !kept {
			t.Errorf("%s: the caller's own arguments were changed: %v", tc.name, tc.args)
		}
		if tc.refused != "" {
			if !got.isError || !strings.Contains(got.text, tc.refused) || len(invoker.calls) != 0 {
				t.Errorf("%s: %s, ran %+v", tc.name, got.text, invoker.calls)
			}
			continue
		}
		if len(invoker.calls) != 1 || invoker.calls[0].Stdin == nil || *invoker.calls[0].Stdin != "return 1" {
			t.Errorf("%s: %s, ran %+v", tc.name, got.text, invoker.calls)
		}
	}
	if got := (&Server{Surface: surface}).callTool(t.Context(), codemode.ToolSearch, map[string]any{"code": "tap"}); !strings.Contains(got.text, `is not an argument of search`) {
		t.Errorf("search has no script: %s", got.text)
	}
	// A client that reads the file on its own machine refuses the two there.
	agent := &Server{Surface: surface, ClientFiles: true, Folders: folders}
	for arguments, want := range map[string]string{`{"code":"x","file":"check.js"}`: "execute takes script or file, not both", `{"code":"x","script":"y","file":"check.js"}`: "they differ"} {
		_, answer, err := agent.ClientRequest(t.Context(), []byte(`{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"execute","arguments":`+arguments+`}}`))
		if err != nil || !strings.Contains(string(answer), want) {
			t.Errorf("%s: %s (%v)", arguments, answer, err)
		}
	}
}
