package frontdocs

import "frostline/cli/argparse"

// AgentDevicePage is `frostline agent-device --help` and `frostline help agent-device` (cli/agentdevice).
var AgentDevicePage = argparse.Page{
	Summary: "Drive a device with an agent-device client",
	Body: "Serves the open agent-device daemon protocol (rpc protocol 3) on 127.0.0.1 for one device, so an unmodified " +
		"agent-device CLI, MCP server or skill drives it. Each request becomes an ordinary Frostline call as you, on this machine " +
		"or through --context, with the same token scope, device pin and audit. An independent implementation, not affiliated " +
		"with Callstack.",
	Usage: []string{"frostline [--context NAME] agent-device --device NAME -- CMD [ARGS...]",
		"frostline [--context NAME] agent-device --device NAME [--config-out PATH]"},
	Sections: []argparse.Section{
		{Title: "Forms", Rows: []argparse.Row{
			{Label: "-- CMD ARGS...", Text: "run CMD with AGENT_DEVICE_DAEMON_BASE_URL and AGENT_DEVICE_DAEMON_AUTH_TOKEN set; the adapter exits with it"},
			{Label: "(no CMD)", Text: "standalone: write a --remote-config file under $XDG_RUNTIME_DIR (mode 0600) and serve until Ctrl-C"},
			{Label: "--config-out PATH", Text: "standalone: write the file here instead; its folder must be yours with mode 0700"},
		}},
		{Title: "Commands served", Text: "health, devices, capabilities, open APP [--relaunch], close, snapshot [-i], " +
			"press/click REF|X Y [--double-tap|--hold-ms MS] [--settle], fill REF TEXT [--settle] (empty TEXT clears the field), " +
			"type TEXT, scroll up|down|left|right [AMOUNT] [--pixels N], back [--settle], screenshot, and the lease calls. Refs " +
			"come from the last snapshot (@e3, or pinned: @e3~s12 or @e3-s12). Every other command, and every other flag that " +
			"asks for something, is refused and runs nothing; --settle-quiet and --timeout are taken, and the core's own " +
			"settle decides the wait."},
		{Title: "Secure fields", Text: "A password field is listed with password true and no value. Text filled into it, or " +
			"typed after a tap on it, goes to the box as a secret on the call's input (type --secret): it is in no argument, " +
			"reply or log line, and must be one line of keys a US keyboard has. Text goes as plain only into a field the " +
			"session's own last snapshot shows is plain; after coordinates, a ref from another snapshot, open, scroll, back, " +
			"a failed input, or a line break or tab in the text, the adapter reads the screen and sends what follows as a " +
			"secret when any password field is on it. An app that moves focus by itself after a tap on a plain field is not " +
			"seen."},
		{Title: "Limits", Text: "open takes an app installed on the box (frostline app list), never a path or URL. Screenshots " +
			"stay in memory for one download. Only your own processes outside every device may connect; a client that puts " +
			"the secret on its command line ends the adapter. In the standalone form another process can take the port once the " +
			"adapter has stopped, and a SIGKILL leaves the file behind: prefer -- CMD."},
	},
	Examples: []string{"frostline agent-device --device d1 -- agent-device snapshot -i",
		"frostline --context team agent-device --device d1 -- claude"},
	SeeAlso: []string{"frostline help mcp"},
}
