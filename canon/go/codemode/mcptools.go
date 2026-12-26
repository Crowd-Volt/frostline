package codemode

// Code Mode run bounds the MCP execute tool advertises (frostline_run.py MAX_TIMEOUT_S, MIN_OUT_TOKENS,
// MAX_OUT_TOKENS, MAX_SCRIPT_BYTES).
const (
	MaxTimeoutSeconds = 600
	MinOutTokens      = 256
	MaxOutTokens      = 20000
	MaxScriptBytes    = 64 * 1024
)

// timeoutDescription is the execute timeout's schema text: the default a run gets (frostline_run.py DEFAULT_TIMEOUT_S,
// checked by test_codemode_friction.py) and the ceiling.
const timeoutDescription = "Host seconds the script may run (default 300, up to 600)."

// MCP tool names.
const (
	ToolExecute = "execute"
	ToolSearch  = "search"
)

const searchToolDescription = "Find code-mode operations and their TypeScript declarations."

func str(s string) *value    { return &value{kind: kindString, str: s} }
func num(s string) *value    { return &value{kind: kindNumber, str: s} }
func obj(m ...member) *value { return &value{kind: kindObject, members: m} }
func field(key string, v *value) member {
	return member{key: key, value: v}
}

func strs(items []string) *value {
	list := &value{kind: kindArray}
	for _, item := range items {
		list.items = append(list.items, str(item))
	}
	return list
}

// schemaObject is frostline_mcp.obj: an object schema with no required fields and no other properties.
func schemaObject(properties ...member) *value {
	return obj(
		field("type", str("object")),
		field("properties", obj(properties...)),
		field("required", &value{kind: kindArray}),
		field("additionalProperties", &value{kind: kindBool}),
	)
}

// mcpTools is frostline_mcp.listed_tools(): name, description and input schema of execute and search.
func (s *Surface) mcpTools() []*value {
	execute := schemaObject(
		field("script", obj(field("type", str("string")), field("description", str("JavaScript or TypeScript source, up to 64 KiB")))),
		field("file", obj(field("type", str("string")), field("description", str("Instead of script: a check file on your machine "+
			"(.ts, .js, or a .yaml Maestro flow). Its text is sent, up to 64 KiB. Save checks this way so the file you ran is the "+
			"check CI runs. The app under test is already running in a saved check.")))),
		field("lang", obj(field("type", str("string")), field("enum", strs([]string{"js", "ts"})),
			field("description", str("Not needed: types are recognised. ts for a script with types under // @ts-nocheck")))),
		field("device", obj(field("type", str("string")), field("description", str("A device you own. Defaults to this session’s device.")))),
		field("timeout", obj(field("type", str("number")), field("description", str(timeoutDescription)), field("minimum", num("0.5")), field("maximum", num("600.0")))),
		field("wait", obj(field("type", str("number")), field("minimum", num("0")), field("maximum", num("600.0")))),
		field("out_tokens", obj(field("type", str("integer")), field("minimum", num("256")), field("maximum", num("20000")))),
	)
	search := schemaObject(
		field("query", obj(field("type", str("string")), field("description", str("Operation name or documentation words")), field("maxLength", num("120")))),
		field("namespace", obj(field("type", str("string")), field("enum", strs(s.Namespaces())))),
		field("limit", obj(field("type", str("integer")), field("minimum", num("1")), field("maximum", num("50")))),
		field("offset", obj(field("type", str("integer")), field("minimum", num("0")))),
		field("verbose", obj(field("type", str("boolean")), field("description", str("Every method whole, not only the best match")))),
	)
	return []*value{
		obj(field("name", str(ToolExecute)), field("description", str(s.ExecuteDescription())), field("inputSchema", execute)),
		obj(field("name", str(ToolSearch)), field("description", str(searchToolDescription)), field("inputSchema", search)),
	}
}

// MCPToolNames lists the tools in order.
func (s *Surface) MCPToolNames() []string { return []string{ToolExecute, ToolSearch} }

// MCPToolsJSON renders the tools list as json.dumps renders listed_tools() with the given style.
func (s *Surface) MCPToolsJSON(style JSONStyle) string {
	return (&value{kind: kindArray, items: s.mcpTools()}).render(style)
}

// MCPToolJSON renders one tool, or "" for an unknown name.
func (s *Surface) MCPToolJSON(name string, style JSONStyle) string {
	for _, tool := range s.mcpTools() {
		if tool.text("name") == name {
			return tool.render(style)
		}
	}
	return ""
}

// MCPToolArguments lists the argument names a tool's schema accepts.
func (s *Surface) MCPToolArguments(name string) ([]string, bool) {
	for _, tool := range append(s.mcpTools(), s.machineTools()...) {
		if tool.text("name") != name {
			continue
		}
		properties := tool.get("inputSchema").get("properties")
		names := make([]string, 0, len(properties.members))
		for _, m := range properties.members {
			names = append(names, m.key)
		}
		return names, true
	}
	return nil, false
}
