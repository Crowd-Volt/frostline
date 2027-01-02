package reviewflow

import "frostline/cli/argparse"

// HelpPage is `frostline review --help` and `frostline help review`.
var HelpPage = argparse.Page{ //nolint:gochecknoglobals // a page, as every front command has one
	Summary: "What did this change do to the app?",
	Body: "Plays the same steps on the old and the new build, on phones of its own, and sorts what differs: what you asked for, what is a " +
		"surprise, what only moved, what got slower. It reads the elements and the pictures of every screen, how the screens move frame by " +
		"frame, crashes, errors, taps that do nothing and pictures that flash by. A difference has to show twice, and the old build is " +
		"played twice more when something unexpected shows, so what comes and goes by itself is left out. It takes one to several minutes and goes on when your call ends: the same call finds it again.",
	Usage: []string{"frostline review BEFORE AFTER --flow FILE [--meant NAME] [flags]", "frostline review --check FOLDER [BEFORE AFTER]"},
	Sections: []argparse.Section{
		{Title: "Arguments", Rows: []argparse.Row{
			{Label: "BEFORE AFTER", Text: "the old and the new build: names from `frostline app list`, or paths of a .app"},
		}},
		{Title: "Flags", Rows: []argparse.Row{
			{Label: "--flow FILE", Text: "the steps: a Maestro flow (.yaml), or a script with d in it (.ts, .js)"},
			{Label: "-e, --env NAME=VALUE", Text: "a ${NAME} of the flow (repeatable). Not for a secret: the answer keeps the steps"},
			{Label: "--meant NAME", Text: "what you meant to change, as it is on the screen: a label or an id (repeatable). Its change is not a surprise"},
			{Label: "--dark", Text: "look once more in dark mode"},
			{Label: "--large-text", Text: "look once more with large text"},
			{Label: "--slow-network", Text: "look once more on a slow connection (3G), where what waits for the server shows"},
			{Label: "--no-motion", Text: "leave out the plays frame by frame, and the second ones when nothing differs: quicker, and nothing about how the screens move"},
			{Label: "--times N", Text: "play each side N times to time the taps (default: only when one seems slower)"},
			{Label: "--name TEXT", Text: "what to call it (default: the flow's name)"},
			{Label: "--out DIR", Text: "put the answer into this new or empty folder"},
			{Label: "--check FOLDER", Text: "is this answer true? Makes it again from its recordings, without a phone, and compares the builds' files when you name them"},
			{Label: "--wait SECONDS", Text: "stop waiting after this long (exit 5); the review goes on"},
		}},
		{Title: "The answer", Text: "A short text, or with --json one line for an agent. The folder it names holds review.json with everything, " +
			"the pictures of both sides, and every recording it was read from with its sum. before.files and after.files say which builds: " +
			"cd My.app && find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum"},
		{Title: "Exit codes", Rows: []argparse.Row{
			{Label: "0", Text: "an answer, whatever it says"},
			{Label: "1", Text: "no answer, or one that does not hold (--check)"},
			{Label: "2", Text: "usage: nothing was played"},
			{Label: "5", Text: "--wait passed; the review goes on"},
		}},
	},
	Examples: []string{
		"frostline review MyAppOld MyApp --flow buy.yaml --meant \"Pay button\"",
		"frostline review old/MyApp.app new/MyApp.app --flow buy.yaml --dark --json",
	},
}
