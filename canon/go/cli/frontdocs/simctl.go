package frontdocs

import "frostline/cli/argparse"

// SimctlPage is `frostline help simctl`.
var SimctlPage = argparse.Page{
	Summary: "Apple's simctl for build scripts and CI lines",
	Body: "Answers eight words of xcrun simctl with Apple's texts and exit codes, so that a line written for a Mac goes on working. " +
		"Every phone type is a simulator with each iOS that is set up here, under a UDID that stays the same on every machine. The build " +
		"tools' xcrun simctl comes here too.",
	Usage: []string{"frostline simctl WORD ..."},
	Sections: []argparse.Section{
		{Title: "Words", Rows: []argparse.Row{
			{Label: "list [-j] [SECTION] [TERM]", Text: "device types, runtimes, devices and pairs, as text or JSON"},
			{Label: "boot DEVICE", Text: "start a phone; it is up when the command ends"},
			{Label: "bootstatus DEVICE [-b]", Text: "wait until it is up; -b starts it"},
			{Label: "install DEVICE PATH.app", Text: "add an app, for all phones of your account (frostline app add)"},
			{Label: "launch DEVICE BUNDLE", Text: "end what is open on the phone and start an added app; prints BUNDLE: PID"},
			{Label: "io DEVICE screenshot FILE", Text: "write the screen as a PNG; - is the output"},
			{Label: "runtime match list -j", Text: "the iOS that runs what each SDK builds, as fastlane asks"},
			{Label: "shutdown DEVICE|all", Text: "end a phone; all ends those that simctl started, and no other phone of yours"},
		}},
		{Title: "DEVICE", Text: "A UDID, a name, or booted. With a name that several iOS have, the phone that is up is taken, else the one of the default iOS. " +
			"A name and booted mean phones that simctl started; one that frostline up started is in the list too, and only its UDID names it."},
		{Title: "Other words", Text: "Any other word of Apple's is refused by its name with exit 69, and nothing is done; the message names the command of Frostline that does the same, where there is one."},
	},
	Examples: []string{"frostline simctl list devices available -j", "frostline simctl bootstatus 'iPhone 17' -b", "frostline simctl io booted screenshot screen.png"},
	SeeAlso:  []string{"frostline help up"},
}
