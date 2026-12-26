package lifecycle

import (
	"slices"
	"strings"
)

// OwnLocalhost says whether a launch variant's device has a localhost of its own (up --own-localhost, or its account's setting): the runner's
// token, which `up` writes whoever decided it.
func OwnLocalhost(variant string) bool {
	return slices.Contains(strings.Split(variant, "+"), "ownlocalhost")
}

// LocalhostWord is the word of an `up` whose device has the localhost that the device of this launch variant has: "own_localhost",
// "machine_localhost", or "" when nobody said one. What Frostline starts as a device's copy or in its place says it: the device runs an app
// that somebody does not trust, or one that needs a server of the machine.
func LocalhostWord(variant string) string {
	if OwnLocalhost(variant) {
		return "own_localhost"
	}
	if slices.Contains(strings.Split(variant, "+"), "machinelocalhost") {
		return "machine_localhost"
	}
	return ""
}
