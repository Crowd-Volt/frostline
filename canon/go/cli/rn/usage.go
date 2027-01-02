package rn

import "frostline/cli/argparse"

// UsagePage is `frostline help rn` and `frostline rn --help`: the front prints it, on a box and through a context.
var UsagePage = argparse.Page{
	Summary: "React Native Metro for a device, and JavaScript into a release build",
	Body: "up runs a React Native or Expo development build on a device against the Metro that runs on this machine. " +
		"Start Metro and your backends first, then run this where they run (your laptop, after frostline login). In an Expo " +
		"project, up without APP needs no build and no Metro of yours: it fetches Expo Go from Expo, starts the project's " +
		"Metro and opens the project, or names the native packages that Expo Go does not have. up carries Metro and each " +
		"--forward port to the device and returns once the app is ready. " +
		"push puts the project's JavaScript and images into a release build a Mac made once (Release, arm64 simulator), " +
		"with no Mac: it exports here, compiles Hermes bytecode, and adds the app, or writes it to --out. It refuses " +
		"when the project's native code changed since that build.",
	Usage: []string{
		"frostline rn up [APP] [--port PORT] [--forward PORT]... [--wait-for LABEL [--timeout SECONDS]] [--queue SECONDS]",
		"frostline rn up --attach | rn down | rn status",
		"frostline rn reload [--expect LABEL] [--settle SECONDS]",
		"frostline rn devmenu",
		"frostline rn tree [TEXT | X Y] [--all]",
		"frostline rn renders [start | stop] [--all]",
		"frostline rn push APP [--shell PATH.app] [--project DIR] [--hermesc PATH] [--no-warm]",
		"frostline rn push --shell PATH.app --out PATH.app [--entry-file FILE] [--exporter NAME]",
		"frostline rn stamp PATH.app [--project DIR] [--native-input FILE]...",
	},
	Sections: []argparse.Section{
		{Title: "Commands", Rows: []argparse.Row{
			{Label: "up", Text: "launch the app against Metro and leave it running; no APP in an Expo project: Expo Go"},
			{Label: "down", Text: "stop it and its forwards"},
			{Label: "status", Text: "what is running, and the last failed launch's run folder"},
			{Label: "reload", Text: "reload the JavaScript bundle; over Expo Go's error page, open the project again"},
			{Label: "devmenu", Text: "open the app's React Native dev menu (Metro's d)"},
			{Label: "tree", Text: "which component of the project draws what the screen shows, and the line that wrote it; with TEXT or a point, its props and state too"},
			{Label: "renders", Text: "which components render again, how often, how often in vain, and why: start, do what is slow, stop"},
			{Label: "push", Text: "put the project's JavaScript into a release build and add it as APP; later pushes reuse the build"},
			{Label: "stamp", Text: "record the project's native inputs in a build made from it, so a push refuses a native change"},
		}},
		{Title: "Flags", Rows: []argparse.Row{
			{Label: "--port PORT", Text: "Metro's port on this machine's 127.0.0.1 (default 8081)"},
			{Label: "--forward PORT", Text: "a backend on 127.0.0.1 the app calls, at the device address rn up prints " +
				"(repeat up to 7 times)"},
			{Label: "--wait-for LABEL", Text: "up: return once LABEL is on screen: it waits 60 s for it, in an agent's shell only until the screen without it stands still, as with --timeout"},
			{Label: "--timeout SECONDS", Text: "up: at most this long for that LABEL: over sooner when the screen without it stands still for 10 s, or for 2 s with a label like it"},
			{Label: "--queue SECONDS", Text: "up: another phone has the machine or this device: wait in line until it ends, and start then (at most 1800)"},
			{Label: "--attach", Text: "up: hold the session in this process (default: return once ready)"},
			{Label: "--expect LABEL", Text: "reload: wait for LABEL after reloading, up to 120 s, and in an agent's shell as --wait-for does"},
			{Label: "--settle SECONDS", Text: "reload: how long after the reload before it (default 20; a second one right after the first can end the app)"},
			{Label: "--all", Text: "tree: every component that the project wrote, those without a word of their own too; renders: those of libraries too"},
			{Label: "--shell PATH.app", Text: "push: the release build to start from (default: the one the last push of APP used)"},
			{Label: "--out PATH.app", Text: "push: write the app there and add nothing; needs no device"},
			{Label: "--project DIR", Text: "push, stamp: the project (default this folder); its dependencies must be installed"},
			{Label: "--entry-file FILE", Text: "push: the entry the build used (default the exporter's own)"},
			{Label: "--exporter NAME", Text: "push: expo or react-native (default expo when the project has it)"},
			{Label: "--hermesc PATH", Text: "push: the Hermes compiler (default the project's; on arm64 Linux it runs under qemu-x86_64)"},
			{Label: "--native-input FILE", Text: "push, stamp: one more file the native build reads; kept with the build"},
			{Label: "--no-warm", Text: "push: add the app without its first launch"},
		}},
	},
	Examples: []string{"frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home",
		"frostline rn push MyRelease --shell MyApp.app", "frostline rn push --shell MyApp.app --out build/MyApp.app", "frostline rn up   (in an Expo project)"},
	SeeAlso: []string{"frostline net status", "frostline help team"},
}
