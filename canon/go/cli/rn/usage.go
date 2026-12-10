package rn

import "frostline/cli/argparse"

// UsagePage is `frostline help rn` and `frostline rn --help`: the front prints it, on a box and through a context.
var UsagePage = argparse.Page{
	Summary: "React Native Metro for a device",
	Body: "Runs a React Native or Expo development build on a device against the Metro that runs on this machine. " +
		"Frostline starts no Metro and no backend: start them first, then run this where they run (your laptop, after " +
		"frostline login). It carries Metro and each --forward port to the device and returns once the app is ready.",
	Usage: []string{
		"frostline rn up [APP] [--port PORT] [--forward PORT]... [--wait-for LABEL]",
		"frostline rn up --attach | rn down | rn status",
		"frostline rn reload [--expect LABEL] [--settle SECONDS]",
		"frostline rn devmenu",
	},
	Sections: []argparse.Section{
		{Title: "Commands", Rows: []argparse.Row{
			{Label: "up", Text: "launch the app against Metro and leave it running"},
			{Label: "down", Text: "stop it and its forwards"},
			{Label: "status", Text: "what is running, and the last failed launch's run folder"},
			{Label: "reload", Text: "reload the JavaScript bundle"},
			{Label: "devmenu", Text: "open the app's React Native dev menu (Metro's d)"},
		}},
		{Title: "Flags", Rows: []argparse.Row{
			{Label: "--port PORT", Text: "Metro's port on this machine's 127.0.0.1 (default 8081)"},
			{Label: "--forward PORT", Text: "a backend on 127.0.0.1 the app calls, at the device address rn up prints " +
				"(repeat up to 7 times)"},
			{Label: "--wait-for LABEL", Text: "return once LABEL is on screen"},
			{Label: "--attach", Text: "up: hold the session in this process (default: return once ready)"},
			{Label: "--expect LABEL", Text: "reload: wait for LABEL after reloading"},
			{Label: "--settle SECONDS", Text: "reload: how long to wait for the screen to settle"},
		}},
	},
	Examples: []string{"frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home"},
	SeeAlso:  []string{"frostline net status", "frostline help team"},
}
