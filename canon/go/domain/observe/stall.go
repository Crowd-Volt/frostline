package observe

import "frostline/domain/nextstep"

// What a call says about a device whose app is between two starts.
const (
	RelaunchingText  = "the device is relaunching"
	RelaunchLeftText = "the device relaunch was abandoned; nothing is finishing it"
)

// RelaunchingStep waits until the device is ready (again): a call that reads or touches the screen is refused at once until then.
func RelaunchingStep() nextstep.Step {
	return nextstep.Frostline("wait", "--for", "ready").Hint("then try again")
}

// RelaunchLeftStep starts the relaunch again that ended before it was done: no wait would see its end.
func RelaunchLeftStep() nextstep.Step {
	return nextstep.Frostline("relaunch").Hint("or take the device down if you started it")
}

// StallStep is the next step after a read that the app did not answer in time, by where the read stopped ("no-pickup", "blocked", "queued",
// "walking").
func StallStep(state string) nextstep.Step {
	switch state {
	case "no-pickup":
		return SeeScreen().Or(nextstep.Frostline("relaunch")).Hint("the picture needs no answer of the app; relaunch restarts the app and keeps its data")
	case "blocked":
		return nextstep.Frostline("relaunch").Hint("it restarts the app and keeps its data; trying again only helps if the app is busy rather than blocked")
	}
	return nextstep.Frostline("wait", "--still", "--timeout", "20").Or(nextstep.Frostline("relaunch")).
		Hint("then try again; if reads keep timing out, relaunch restarts the app and keeps its data")
}
