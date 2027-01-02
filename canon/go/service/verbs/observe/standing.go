package observeverbs

import (
	"errors"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
)

// HeldPictureFailed is the answer when a device whose clock is held could not render its screen once more for a native-scale
// picture: the clock's own words (an older kit's phone, a take that holds the clock for itself, a freeze that ended). False when err
// is another fault.
func HeldPictureFailed(device wire.DeviceID, err error) (service.Reply, bool) {
	var fault *ports.ClockFault
	if !errors.As(err, &fault) {
		return service.Reply{}, false
	}
	return failed(fault).For(device).Outcome(), true
}
