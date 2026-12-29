package frontdocs

import "frostline/cli/argparse"

// ViewPage is `frostline view --help` and `frostline help view` (cli/view).
var ViewPage = argparse.Page{
	Summary: "Your devices in a browser",
	Body: "Starts this account's browser view, if it is not running, and prints its link. The page shows every device of this " +
		"account, drawn live, with the calls an agent makes on it. Take over a device to drive it with the mouse and keyboard, " +
		"and give it back with a note for the agent. The server is the kit's live.py, run as your systemd user unit " +
		"frostline-view. It listens on loopback, on a port of this account's own, and keeps it until --stop. With --device NAME the " +
		"link opens on that device.",
	Usage: []string{"frostline view [--drawn] [--listen ADDR:PORT] [--no-scene] [--new-token] [--json]", "frostline view --keep [--json]", "frostline view --stop"},
	Sections: []argparse.Section{
		{Title: "Flags", Rows: []argparse.Row{
			{Label: "--drawn", Text: "draw the devices in the browser from their own layers, sharp at any size, and a list moves under your finger before the device answers; the device's pictures show wherever the drawing does not know, and when the browser cannot draw. A preview: off unless asked for, and a frostline view without it goes back to pictures"},
			{Label: "--keep", Text: "the link of the page as it runs now, whatever it was started with; a page is started only when none runs. For whoever hands the link to somebody, such as an agent when its work is done"},
			{Label: "--listen ADDR:PORT", Text: "listen here instead: loopback or the tailnet (100.64.0.0/10) only, since the page is plain HTTP (a LAN address is refused); PORT 0 takes any free one. The page stays there until --stop or another --listen"},
			{Label: "--no-scene", Text: "pictures only: the server cannot be asked for a drawn view either"},
			{Label: "--new-token", Text: "make a new token; every open page and every link given out ends"},
			{Label: "--stop", Text: "stop the server"},
			{Label: "--json", Text: "print {url, listen, scene, reach, opens}, and drawn: true with --drawn. reach is this-machine or tailnet, and opens says in words who can open the link; wider is the command that makes it open in your tailnet, when this machine is in one"},
		}},
		{Title: "The link", Text: "The link holds your token, after #, so the browser never sends it in a request line. Anyone " +
			"with the link can see and drive your devices: keep it like an ssh key. The browser's history may keep it too. It is " +
			"printed to this terminal only, never to the server's journal, and only once this account's own server holds the " +
			"port; the page sends the token only to a server that first proves it holds it. From a laptop, forward the port: ssh -N -L PORT:127.0.0.1:PORT you@BOX, then open the " +
			"link there. Share one device for an hour from the page itself (Share access)."},
	},
	Examples: []string{"frostline view", "frostline --device demo view --keep --json", "frostline view --stop"},
	SeeAlso:  []string{"frostline help look"},
}
