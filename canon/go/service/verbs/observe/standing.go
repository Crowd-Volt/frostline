package observeverbs

import (
	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/service"
)

// StandingNative refuses a native-scale picture of a device whose clock is held: DisplayHost renders one at a frame step
// only. The frame on screen is read at the screen's own size.
func StandingNative(device wire.DeviceID) service.Reply {
	f := service.Fail(service.ClassUsage, "the device clock is held: the screen can be read at its own size, but a native-scale "+
		"picture is rendered at a frame step only (nothing was taken)")
	f.Step = observe.SeeScreen().Hint("the held frame, at its own size; or let the clock go on first").Or(nextstep.Frostline("frame", "resume"))
	return f.For(device).Outcome()
}
