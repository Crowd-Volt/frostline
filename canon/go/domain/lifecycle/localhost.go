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

// SameLocalhost gives the words of an `up` the localhost that the device of this launch variant has. What Frostline starts as a device's copy
// or in its place has the same one: the device runs an app that somebody does not trust, or one that needs a server of the machine.
func SameLocalhost(words map[string]any, variant string) {
	if OwnLocalhost(variant) {
		words["own_localhost"] = true
	} else if slices.Contains(strings.Split(variant, "+"), "machinelocalhost") {
		words["machine_localhost"] = true
	}
}
