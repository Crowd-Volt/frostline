// Package appium is `frostline appium`: it runs WebDriverAgent, the XCUITest runner Appium's XCUITest driver talks to, on a
// device as a UI test that never ends, so an unmodified Appium server drives the device through appium:webDriverAgentUrl.
// The person brings WebDriverAgent (Appium's release zip, or their own build): it embeds Apple's XCTest frameworks, so the kit
// never ships it.
package appium

import (
	"strconv"
	"strings"
)

const (
	// DefaultPort is WebDriverAgent's own default; its MJPEG stream is on the port mjpegOffset above it.
	DefaultPort = 8100
	// DefaultMinutes is how long the device stays up when --minutes is not given.
	DefaultMinutes = 60
	mjpegOffset    = 1000
	maxMinutes     = 1440
	// DefaultDevice names the device when the line names none.
	DefaultDevice = "appium"
)

// Options is one `frostline appium` line.
type Options struct {
	WDA     string // Appium's WebDriverAgentRunner-Build-Sim-arm64.zip, or a folder that holds WebDriverAgentRunner-Runner.app
	App     string // the app under test (.app): the one app WebDriverAgent can launch in this run
	Port    int
	Minutes int
}

// Usage is the line's shape, for refusals.
const Usage = "frostline [--device NAME] appium --wda PATH --app PATH.app [--port N] [--minutes N]"

// Parse reads the words after `appium`; problem is a usage refusal.
func Parse(args []string) (o Options, problem string) {
	o = Options{Port: DefaultPort, Minutes: DefaultMinutes}
	for i := 0; i < len(args); i++ {
		name, value, inline := strings.Cut(args[i], "=")
		if !inline {
			switch name {
			case "--wda", "--app", "--port", "--minutes":
				if i+1 >= len(args) {
					return o, name + " needs a value: " + Usage
				}
				i++
				value = args[i]
			}
		}
		switch name {
		case "--wda":
			o.WDA = value
		case "--app":
			o.App = value
		case "--port", "--minutes":
			n, err := strconv.Atoi(value)
			switch {
			case err != nil:
				return o, name + " takes a whole number, not " + strconv.Quote(value)
			case name == "--port" && (n < 1024 || n+mjpegOffset > 65535):
				return o, "--port is 1024.." + strconv.Itoa(65535-mjpegOffset) + " (the MJPEG stream is on the port 1000 above it)"
			case name == "--minutes" && (n < 1 || n > maxMinutes):
				return o, "--minutes is 1.." + strconv.Itoa(maxMinutes)
			case name == "--port":
				o.Port = n
			default:
				o.Minutes = n
			}
		case "--context":
			return o, "put --context before appium; appium runs on the box itself: " + Usage
		default:
			return o, "unknown argument " + args[i] + ": " + Usage
		}
	}
	switch {
	case o.WDA == "":
		return o, "--wda PATH is required: Appium's WebDriverAgentRunner-Build-Sim-arm64.zip, or a folder holding WebDriverAgentRunner-Runner.app (frostline help appium)"
	case o.App == "":
		return o, "--app PATH.app is required: the app under test, the one app WebDriverAgent can launch in this run"
	}
	return o, ""
}
