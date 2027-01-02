package codemode

import (
	"strconv"
	"strings"
	"sync"

	"frostline/schema"
)

// The tools that act on the machine the agent runs on, not on the box: Metro and the app's backends live there, so
// `rn up` and `net forward` are run by the front the agent started (cli/machine), never by a script on the box. The box's MCP
// server lists them for a session behind a front that can run them (ClientFiles); older fronts never see them.
const (
	ToolRN  = "rn"
	ToolNet = "net"
	ToolApp = "app" // add a simulator build from this machine's folders (cli/machine/app.go)
)

// The rn tool is the extension's (RULING-rn-extension-1123 keeps React Native out of the box's kit and its catalog): the front that
// carries the extension declares it here, beside the catalog's own caller tools.
const (
	rnToolDescription = "Run a React Native or Expo dev build on your device against the Metro on THIS machine (the agent's): " +
		`rn({action: "up", app: "MyApp", port: 8081, forward: [3000], waitFor: "Home"}). Start Metro and backends first. ` +
		"Expo project without its own build: run `frostline rn up` in a shell there (this tool starts no program). " +
		"Each forward is a port of this machine's 127.0.0.1 that the app calls at the address net({action: \"status\"}) " +
		"gives. It returns once the app is ready. rn({action: \"down\"}) ends its forwards, this session all of yours. " +
		"devmenu opens the dev menu; rn({action: \"tree\", text: \"Sign in\"}) names its component and line. " +
		"Action renders (text start, then stop): what renders again and why. " +
		"Scripts cannot: d.rn.* only says so."
	rnToolKeywords = "react native expo metro packager dev client backend forward rn up dev menu devmenu component tree render"
	// the extension's own search words for the catalog's net tool: the Metro bundler is what its forwards carry
	netExtensionKeywords = "metro"
	rnToolSignature      = `rn(options: { action: "up" | "down" | "status" | "reload" | "devmenu" | "tree" | "renders"; app?: string; port?: number; ` +
		`forward?: number[]; waitFor?: string; text?: string; device?: string }): Result`
)

// callerTools are the tools of the catalog's `caller_tools`: one per namespace whose operations run on the agent's machine (site
// caller). Their descriptions, actions and option schemas are verbs.json data; nothing about them is written here.
func (s *Surface) callerTools() *value { return s.contract.get("caller_tools") }

var machineToolNames = sync.OnceValue(func() []string {
	root, err := decodeOrdered(schema.CodeModeContract())
	if err != nil {
		return nil
	}
	names := []string{ToolRN}
	for _, m := range root.get("caller_tools").members {
		names = append(names, m.key)
	}
	return names
})

// MachineToolNames lists the tools a front that can act on its own machine adds, in the catalog's order.
func MachineToolNames() []string { return machineToolNames() }

// machineTools is the schema of the machine tools: `action` is the leaf of the tool's operations, the other properties are
// the catalog's.
func (s *Surface) machineTools() []*value {
	port := func(text string) *value {
		return obj(field("type", str("integer")), field("description", str(text)), field("minimum", num("1")), field("maximum", num("65535")))
	}
	device := field("device", obj(field("type", str("string")), field("description", str("A device you own. Defaults to this session’s device."))))
	rn := schemaObject(
		field("action", obj(field("type", str("string")), field("enum", strs([]string{"up", "down", "status", "reload", "devmenu", "tree", "renders"})))),
		field("app", obj(field("type", str("string")), field("description", str("The added app to run (rn up)")), field("maxLength", num("128")))),
		field("port", port("Metro's port on this machine's 127.0.0.1 (default 8081)")),
		field("forward", obj(field("type", str("array")), field("items", port("a backend port on this machine")), field("maxItems", num("7")))),
		field("waitFor", obj(field("type", str("string")), field("description", str("return once this label is on screen")), field("maxLength", num("200")))),
		field("text", obj(field("type", str("string")), field("description", str("tree: a text, label, identifier or component; renders: start, stop")), field("maxLength", num("200")))),
		device,
	)
	rn.members = replaceMember(rn.members, "required", strs([]string{"action"}))
	tools := []*value{obj(field("name", str(ToolRN)), field("description", str(rnToolDescription)), field("inputSchema", rn))}
	for _, tool := range s.callerTools().members {
		actions := &value{kind: kindArray}
		for _, action := range tool.value.get("actions").items {
			actions.items = append(actions.items, str(action.str))
		}
		properties := []member{field("action", obj(field("type", str("string")), field("enum", actions)))}
		properties = append(properties, tool.value.get("properties").members...)
		input := schemaObject(properties...)
		input.members = replaceMember(input.members, "required", strs([]string{"action"}))
		tools = append(tools, obj(field("name", str(tool.key)), field("description", str(tool.value.text("description"))), field("inputSchema", input)))
	}
	return tools
}

func replaceMember(members []member, key string, v *value) []member {
	for i := range members {
		if members[i].key == key {
			members[i].value = v
		}
	}
	return members
}

// MCPToolsWithMachine renders the tools list with the machine tools after execute and search.
func (s *Surface) MCPToolsWithMachine(style JSONStyle) string {
	return (&value{kind: kindArray, items: append(s.mcpTools(), s.machineTools()...)}).render(style)
}

type machineEntry struct {
	Entry
	keywords string
}

// machineSearchEntries lists the machine tools as search shows them (they are MCP tools, not d.* methods, so Entries and
// fl.d.ts do not carry them): the signature is rendered from the option schemas, the keywords are the catalog's.
func (s *Surface) machineSearchEntries() []machineEntry {
	entries := []machineEntry{{Entry{Path: ToolRN, Description: rnToolDescription, Signature: rnToolSignature}, rnToolKeywords}}
	for _, tool := range s.callerTools().members {
		var actions []string
		for _, action := range tool.value.get("actions").items {
			actions = append(actions, strconv.Quote(action.str))
		}
		fields := []string{"action: " + strings.Join(actions, " | ")}
		for _, property := range tool.value.get("properties").members {
			fields = append(fields, property.key+"?: "+schemaType(property.value))
		}
		entries = append(entries, machineEntry{Entry{
			Path:        tool.key,
			Description: tool.value.text("description"),
			Signature:   tool.key + "(options: { " + strings.Join(fields, "; ") + " }): Result",
		}, withExtensionWords(tool.key, tool.value.text("keywords"))})
	}
	return entries
}

// schemaType is the TypeScript of a JSON schema property of a machine tool.
func schemaType(property *value) string {
	switch kind := property.text("type"); kind {
	case "integer":
		return "number"
	case "array":
		return schemaType(property.get("items")) + "[]"
	default:
		return kind
	}
}

func withExtensionWords(tool, keywords string) string {
	if tool == ToolNet {
		return keywords + " " + netExtensionKeywords
	}
	return keywords
}
