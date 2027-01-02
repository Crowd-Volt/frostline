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
		{Title: "Commands served", Text: "health, devices, capabilities, open APP|LINK [--relaunch], close, snapshot [-i], " +
			"press/click TARGET [--double-tap|--hold-ms MS] [--settle], fill TARGET TEXT [--settle] (empty TEXT clears the field), " +
			"type TEXT, scroll up|down|left|right [AMOUNT] [--pixels N], back [--settle], screenshot, find, get, is, wait, alert, " +
			"the commands under Gestures and the device, and the lease calls. Every other command, and every other flag that asks for something, is refused and runs nothing; " +
			"--settle-quiet and the --timeout of a press are taken, and the core's own settle decides the wait."},
		{Title: "Targets", Text: "A target is a ref of the last snapshot (@e3, or pinned: @e3~s12 or @e3-s12), x y, or a selector: " +
			"terms that must all hold, with || between alternatives (role=button label=\"Log in\" || id=login). Keys: id, role, text, " +
			"label, value; visible, hidden, editable, selected, checked, focused, enabled, hittable. A selector that names more " +
			"than one element taps nothing and lists them."},
		{Title: "Reading and waiting", Rows: []argparse.Row{
			{Label: "find [BY] QUERY ACTION", Text: "BY: text, label, value, role, id; ACTION: click (default), list, focus, fill, type, exists, wait, get text|attrs"},
			{Label: "get text|attrs TARGET", Text: "one element's text, or all that is known of it, as it is now"},
			{Label: "is CHECK SELECTOR", Text: "visible, hidden, exists, absent, editable, selected, checked, focused, text VALUE; a no fails the command"},
			{Label: "wait FORM [MS]", Text: "a time, text TEXT, a ref, a selector, absent SELECTOR, or stable; 10 s unless MS says so, at most 5 minutes"},
			{Label: "alert [get|wait|accept|dismiss]", Text: "an alert of the app or of iOS (a permission prompt); --label names the button when the labels do not say"},
			{Label: "logs read [LINES] [CURSOR]", Text: "the app's log from its start, 100 lines unless LINES says so, at most 500; the cursor of an answer goes on from there"},
			{Label: "logs path | mark | clear | start | stop | doctor", Text: "path hands over a copy as a file, app-NAME.log; mark tells the cursor of now; clear makes read and path begin now. The log is always kept: start and stop change nothing"},
			{Label: "network dump [CALLS] [WHAT]", Text: "the app's newest HTTP calls, 25 unless CALLS says so, at most 200; WHAT: summary (default), headers, body, all. Passwords, tokens and cookies are hidden. The record begins with the first dump: open APP --relaunch then records from the app's first call"},
			{Label: "record start | stop", Text: "a film of the screen with a dot at each touch, handed over at stop, 8 MiB at most; 15 frames a second unless --fps says so, and 1800 frames at most (2 minutes); --hide-touches leaves the dots out. One at a time, and it ends with the adapter"},
		}},
		{Title: "Gestures and the device", Rows: []argparse.Row{
			{Label: "longpress TARGET [MS]", Text: "hold a target; 800 ms unless MS says so"},
			{Label: "swipe X1 Y1 X2 Y2", Text: "--count N, --pause-ms MS, --pattern one-way|ping-pong"},
			{Label: "focus X Y", Text: "tap the field at a point"},
			{Label: "home | appstate | shake", Text: "send the app to the background (open brings it back), name the app, shake the device"},
			{Label: "orientation SIDE", Text: "portrait, portrait-upside-down, landscape-left, landscape-right"},
			{Label: "clipboard read | write TEXT", Text: "the device's clipboard"},
			{Label: "keyboard [status|dismiss|enter|press KEY]", Text: "is it up, hide it, or press a key: a letter, a digit, or a name such as tab"},
			{Label: "settings NAME STATE", Text: "appearance light|dark; text-size SIZE; location on|off|set LAT LON; faceid|touchid match|nonmatch|enroll|unenroll; permission grant|deny|reset TARGET"},
		}},
		{Title: "Secure fields", Text: "A password field is listed with password true and no value. Text filled into it, or " +
			"typed after a tap on it, goes to the box as a secret on the call's input (type --secret): it is in no argument, " +
			"reply or log line, and must be one line of keys a US keyboard has. Text goes as plain only into a field the " +
			"session's own last snapshot shows is plain; after coordinates, a ref from another snapshot, open, scroll, back, " +
			"a failed input, or a line break or tab in the text, the adapter reads the screen and sends what follows as a " +
			"secret when any password field is on it. An app that moves focus by itself after a tap on a plain field is not " +
			"seen."},
		{Title: "Limits", Text: "open takes an app installed on the box (frostline app list), a link (myapp://cart, https://…) for the app that " +
			"runs, or both; never a path or a file: link. Screenshots, films and copies of the log " +
			"stay in memory for one download. Only your own processes outside every device may connect; a client that puts " +
			"the secret on its command line ends the adapter. In the standalone form another process can take the port once the " +
			"adapter has stopped, and a SIGKILL leaves the file behind: prefer -- CMD."},
	},
	Examples: []string{"frostline agent-device --device d1 -- agent-device snapshot -i",
		"frostline --context team agent-device --device d1 -- claude"},
	SeeAlso: []string{"frostline help mcp"},
}
