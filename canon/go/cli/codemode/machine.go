package codemode

// The tools that act on the machine the agent runs on, not on the box: Metro and the app's backends live there, so
// `rn up` and `forward` are run by the front the agent started (cli/machine), never by a script on the box. The box's MCP
// server lists them for a session behind a front that can run them (ClientFiles); older fronts never see them.
const (
	ToolRN      = "rn"
	ToolForward = "forward"
)

const (
	rnToolDescription = "Run a React Native or Expo dev build on your device against the Metro on THIS machine (where you run the agent): " +
		`rn({action: "up", app: "MyApp", port: 8081, forward: [3000], waitFor: "Home"}). Start Metro and your backends first; ` +
		"each forward port is a backend on this machine's 127.0.0.1 that the app calls, at the address forward({action: \"address\"}) " +
		"gives. It returns once the app is ready and keeps the forwards until rn({action: \"down\"}) or this session ends, which also ends the forwards you started. " +
		"A script cannot do this: d.rn.* only says so."
	forwardToolDescription = "Carry a backend on THIS machine to the device (the machine you run the agent on, not the box): " +
		`forward({action: "allow", target: "localhost:8081"}) once, then forward({action: "start", port: 8081}); ` +
		`forward({action: "address"}) is the address the app uses; "status" lists what this machine carries and "rm" ends one. ` +
		"They act on this session's device, and end when the session ends. Only localhost, 127.0.0.1 and [::1] targets can be allowed here, and the person sees " +
		"them marked as added by an agent: allow anything else yourself with frostline forward allow."
)

// MachineToolNames lists the tools a front that can act on its own machine adds, in order.
func MachineToolNames() []string { return []string{ToolRN, ToolForward} }

// machineTools is the schema of the machine tools.
func machineTools() []*value {
	device := field("device", obj(field("type", str("string")), field("description", str("A device you own. Defaults to this session’s device."))))
	port := func(text string) *value {
		return obj(field("type", str("integer")), field("description", str(text)), field("minimum", num("1")), field("maximum", num("65535")))
	}
	rn := schemaObject(
		field("action", obj(field("type", str("string")), field("enum", strs([]string{"up", "down", "status", "reload"})))),
		field("app", obj(field("type", str("string")), field("description", str("The added app to run (rn up)")), field("maxLength", num("128")))),
		field("port", port("Metro's port on this machine's 127.0.0.1 (default 8081)")),
		field("forward", obj(field("type", str("array")), field("items", port("a backend port on this machine")), field("maxItems", num("7")))),
		field("waitFor", obj(field("type", str("string")), field("description", str("return once this label is on screen")), field("maxLength", num("200")))),
		device,
	)
	rn.members = replaceMember(rn.members, "required", strs([]string{"action"}))
	forward := schemaObject(
		field("action", obj(field("type", str("string")), field("enum", strs([]string{"address", "status", "allow", "start", "rm"})))),
		field("target", obj(field("type", str("string")), field("description", str("allow: localhost:PORT, 127.0.0.1:PORT or [::1]:PORT")), field("maxLength", num("64")))),
		field("port", port("start: the port the device reaches; rm: the forward to end")),
		field("to", obj(field("type", str("string")), field("description", str("start: the target on this machine, localhost:PORT (default: the same port)")), field("maxLength", num("64")))),
		device,
	)
	forward.members = replaceMember(forward.members, "required", strs([]string{"action"}))
	return []*value{
		obj(field("name", str(ToolRN)), field("description", str(rnToolDescription)), field("inputSchema", rn)),
		obj(field("name", str(ToolForward)), field("description", str(forwardToolDescription)), field("inputSchema", forward)),
	}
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
	return (&value{kind: kindArray, items: append(s.mcpTools(), machineTools()...)}).render(style)
}

type machineEntry struct {
	Entry
	keywords string
}

// machineSearchEntries lists the machine tools as search shows them (they are MCP tools, not d.* methods, so Entries and
// fl.d.ts do not carry them). The words an agent searches with live here, in the front, not in the device catalog.
func machineSearchEntries() []machineEntry {
	return []machineEntry{
		{Entry{Path: ToolRN, Description: rnToolDescription, Signature: `rn(options: { action: "up" | "down" | "status" | "reload"; app?: string; port?: number; ` +
			`forward?: number[]; waitFor?: string; device?: string }): Result`}, "react native expo metro packager dev client backend forward rn up"},
		{Entry{Path: ToolForward, Description: forwardToolDescription, Signature: `forward(options: { action: "address" | "status" | "allow" | "start" | "rm"; ` +
			`target?: string; port?: number; to?: string; device?: string }): Result`}, "tunnel port localhost backend metro url address allow start"},
	}
}
