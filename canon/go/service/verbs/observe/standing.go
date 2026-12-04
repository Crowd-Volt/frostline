package observeverbs

import "frostline/service"

// StandingNative refuses a native-scale picture of a device whose clock is held: DisplayHost renders one at a frame step
// only. The frame on screen is read at the screen's own size.
func StandingNative() service.Reply {
	f := service.Fail(service.ClassUsage, "the device clock is held: the screen can be read at its own size, but a native-scale "+
		"picture is rendered at a frame step only (nothing was taken)")
	f.Next = "frostline look --out PATH   (the held frame), or frostline frame resume first"
	return f.Outcome()
}
