package mcp

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode"
	agentsession "frostline/session"
)

// execute refuses another agent session's device at its entry, in every mode (JavaScript, lang flow, a .yaml or .js file),
// before the front is invoked: no inner call runs and no run lock is taken on that device (REVIEW-2006 G1, G3). Its own device
// and a device no session owns run.
func TestExecuteRefusesAnotherSessionsDeviceAtTheEntry(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	state := t.TempDir()
	store, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("sessb", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	invoker := &fakeInvoker{}
	folders, work := checkFolder(t)
	for _, name := range []string{"check.yaml", "check.js"} {
		if err := os.WriteFile(filepath.Join(work, name), []byte("appId: x\n---\n- tapOn: \"Sign in\"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	server := &Server{Surface: surface, Invoker: invoker, Custody: store.ForeignTo("sessa"),
		Device: func() string { return "a-sessa" }, Folders: folders}
	for name, args := range map[string]map[string]any{
		"javascript": {"script": `d.look()`, "device": "a-sessb"},
		"lang flow":  {"script": "appId: x\n---\n- stopApp\n", "lang": "flow", "device": "a-sessb"},
		"yaml file":  {"file": "check.yaml", "device": "a-sessb"},
		"js file":    {"file": filepath.Join(work, "check.js"), "device": "a-sessb"},
		"wait only":  {"script": `d.wait({ms: 20000})`, "device": "a-sessb"},
	} {
		got := server.callTool(t.Context(), codemode.ToolExecute, args)
		if !got.isError || !strings.Contains(got.text, "device a-sessb belongs to another agent session") || strings.Contains(got.text, "session sessb") ||
			!strings.Contains(got.text, `"refused_by":"custody"`) {
			t.Errorf("%s on B's device: %s", name, got.text)
		}
	}
	if len(invoker.calls) != 0 {
		t.Fatalf("a refused execute invoked the front: %+v", invoker.calls)
	}
	for _, device := range []string{"", "a-sessa", "plain-b"} {
		args := map[string]any{"script": `d.look()`}
		if device != "" {
			args["device"] = device
		}
		server.callTool(t.Context(), codemode.ToolExecute, args)
	}
	if len(invoker.calls) != 3 {
		t.Fatalf("execute on its own or an unowned device was not invoked: %+v", invoker.calls)
	}
}
