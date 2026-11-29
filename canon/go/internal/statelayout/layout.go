// Package statelayout names directories shared with the installed legacy service.
package statelayout

import "path/filepath"

// AgentRoot returns the device and session registry under state. An empty
// state returns the relative path for callers using a pinned state directory.
func AgentRoot(state string) string {
	return filepath.Join(state, "frostline-agent")
}

// DeviceRoot is the state folder of one device (frostline_core.STATE after set_device): the registry's own folder for the
// solo device ("") and devices/NAME under it for a named one. The name is not checked here: callers hand it only a device
// the service already admitted.
func DeviceRoot(state, device string) string {
	if device == "" {
		return AgentRoot(state)
	}
	return filepath.Join(AgentRoot(state), "devices", device)
}

// StandbyClaimLock is the lock `up --warm` holds while it stages and claims the device's standby
// (frostline_warm_pool._standby_lock: fl.STATE / "standby-claim.lock"), and so the lock a stop of that device takes. Every
// Go user names it through this function, so the path cannot differ between them.
func StandbyClaimLock(state, device string) string {
	return filepath.Join(DeviceRoot(state, device), "standby-claim.lock")
}
