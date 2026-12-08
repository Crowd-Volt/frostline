package mcp

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"

	"frostline/codemode"
	"frostline/schema"
)

// serveLines runs request lines through a server and returns each response line decoded.
func serveLines(t *testing.T, server *Server, requests ...string) []map[string]any {
	t.Helper()
	var out bytes.Buffer
	if err := server.Serve(t.Context(), strings.NewReader(strings.Join(requests, "\n")+"\n"), &out); err != nil {
		t.Fatal(err)
	}
	var replies []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		reply := map[string]any{}
		if err := json.Unmarshal([]byte(line), &reply); err != nil {
			t.Fatalf("%v: %s", err, line)
		}
		replies = append(replies, reply)
	}
	return replies
}

// The installed skill went stale on an agent machine from 11-29 to 12-07 (`frostline add` after the CLI moved to `app add`): the
// running server now serves its own build's skill as a resource and a prompt, and its instructions name the version, so an
// agent holding an older copy can tell and read the current one.
func TestTheServerServesItsOwnSkillAndNamesItsVersion(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	version, text := schema.AgentSkillVersion(), schema.AgentSkillText()
	if len(version) != 12 || !strings.HasPrefix(text, schema.AgentSkill()) || !strings.HasSuffix(text, "\n") ||
		!strings.Contains(text[len(schema.AgentSkill()):], "Skill version `"+version+"`") {
		t.Fatalf("version %q, stamp %q", version, text[len(schema.AgentSkill()):])
	}
	replies := serveLines(t, &Server{Surface: surface},
		`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}`,
		`{"jsonrpc":"2.0","id":2,"method":"resources/list"}`,
		`{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"skill://frostline/SKILL.md"}}`,
		`{"jsonrpc":"2.0","id":4,"method":"prompts/list"}`,
		`{"jsonrpc":"2.0","id":5,"method":"prompts/get","params":{"name":"frostline"}}`,
		`{"jsonrpc":"2.0","id":6,"method":"prompts/get","params":{"name":"other"}}`,
		`{"jsonrpc":"2.0","id":7,"method":"prompts/get"}`,
	)
	if len(replies) != 7 {
		t.Fatalf("%d replies", len(replies))
	}
	result := func(i int) map[string]any { r, _ := replies[i]["result"].(map[string]any); return r }
	init := result(0)
	instructions, _ := init["instructions"].(string)
	capabilities, _ := init["capabilities"].(map[string]any)
	if instructions != Instructions || !strings.HasPrefix(instructions, toolInstructions+"\n") || !strings.HasSuffix(instructions, SkillNote()) ||
		!strings.Contains(instructions, "skill://frostline/SKILL.md") || !strings.Contains(instructions, "version "+version) ||
		capabilities["prompts"] == nil || len(instructions) > 4096 {
		t.Fatalf("initialize: %v", init)
	}
	listed, _ := json.Marshal(result(1)["resources"])
	if !strings.Contains(string(listed), `"uri":"skill://frostline/SKILL.md"`) || !strings.Contains(string(listed), `"uri":"frostline://run/fl.d.ts"`) {
		t.Fatalf("resources/list: %s", listed)
	}
	contents, _ := result(2)["contents"].([]any)
	var read map[string]any
	if len(contents) == 1 {
		read, _ = contents[0].(map[string]any)
	}
	if read["text"] != text || read["mimeType"] != "text/markdown" {
		t.Fatalf("resources/read: %v", replies[2])
	}
	prompts, _ := json.Marshal(result(3)["prompts"])
	if !strings.Contains(string(prompts), `"name":"frostline"`) {
		t.Fatalf("prompts/list: %s", prompts)
	}
	messages, _ := result(4)["messages"].([]any)
	if len(messages) != 1 {
		t.Fatalf("prompts/get: %v", replies[4])
	}
	message, _ := messages[0].(map[string]any)
	content, _ := message["content"].(map[string]any)
	if message["role"] != "user" || content["type"] != "text" || content["text"] != text {
		t.Fatalf("prompts/get: %v", message)
	}
	for _, i := range []int{5, 6} {
		failure, _ := replies[i]["error"].(map[string]any)
		message, _ := failure["message"].(string)
		if failure == nil || failure["code"] != float64(codeParams) || !strings.Contains(message, "frostline") {
			t.Fatalf("an unknown prompt: %v", replies[i])
		}
	}
}

// A server whose front sets its own instructions (the box's, with the session's device) keeps them as they are.
func TestSetInstructionsAreSentAsSet(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	replies := serveLines(t, &Server{Surface: surface, Instructions: "set"}, `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`)
	if len(replies) != 1 {
		t.Fatalf("%d replies", len(replies))
	}
	result, _ := replies[0]["result"].(map[string]any)
	if got := result["instructions"]; got != "set" {
		t.Fatalf("%v", got)
	}
}
