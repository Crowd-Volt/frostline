package frontdocs

import "frostline/cli/argparse"

// AppiumPage is `frostline appium --help` and `frostline help appium` (cli/appium).
var AppiumPage = argparse.Page{
	Summary: "Run WebDriverAgent for Appium's XCUITest driver",
	Body: "Runs WebDriverAgent, the XCUITest runner Appium's XCUITest driver talks to, on a device as a UI test that never " +
		"ends, bound to 127.0.0.1. Point an Appium server on the same machine at it with appium:webDriverAgentUrl; the " +
		"command prints the capabilities and holds the device until Ctrl-C or --minutes. Bring WebDriverAgent yourself: " +
		"Appium's WebDriverAgentRunner-Build-Sim-arm64.zip from github.com/appium/WebDriverAgent releases, or your own " +
		"simulator build. It is not part of Frostline.",
	Usage: []string{"frostline [--device NAME] appium --wda PATH --app PATH.app [--port N] [--minutes N]"},
	Sections: []argparse.Section{
		{Title: "Options", Rows: []argparse.Row{
			{Label: "--wda PATH", Text: "the release zip, or a folder holding WebDriverAgentRunner-Runner.app (an Xcode build's products folder)"},
			{Label: "--app PATH.app", Text: "the app under test: the one app WebDriverAgent can launch in this run"},
			{Label: "--port N", Text: "WebDriverAgent's port (default 8100); its MJPEG stream is on N+1000"},
			{Label: "--minutes N", Text: "how long the device stays up (default 60, at most 1440)"},
			{Label: "--device NAME", Text: "the device to run on (default appium)"},
		}},
		{Title: "Capabilities", Text: "platformName iOS, appium:automationName XCUITest, appium:udid frostline, " +
			"appium:platformVersion (printed), appium:webDriverAgentUrl, appium:skipLogCapture true, appium:noReset true. " +
			"Give no app, bundleId or otherApps: the driver would install through a Mac's tools. Start the app with " +
			"mobile: launchApp."},
		{Title: "Limits", Text: "One app per run: launch, terminate, activate and state work for the app under test, and " +
			"another app's launch fails. Installing, removing or listing apps, the device clock, shake and permissions " +
			"use a Mac's tools and fail. Any process on this machine, devices included, can reach the port while it runs. " +
			"Refused on a team box, through --context and under sudo: run it on the box and forward the port with ssh -L."},
	},
	Examples: []string{"frostline appium --wda WebDriverAgentRunner-Build-Sim-arm64.zip --app MyApp.app",
		"appium --use-plugins=inspector --allow-insecure='*:cors'   (Appium Inspector at http://localhost:4723/inspector)"},
	SeeAlso: []string{"frostline help test"},
}
