package ports

import (
	"context"
	"encoding/json"
)

// ForwardList is what a device's forward folder holds: the live forwards and the ones that ended without being removed.
// Every element is one JSON object, its keys in the order the records are shown in.
type ForwardList struct {
	// Live are the forwards whose agent still runs.
	Live []json.RawMessage
	// Ended are the forwards that stopped: the agent's own note of why, or, for an agent that died without one, that it exited.
	Ended []json.RawMessage
}

// ForwardHost is the host side of `forward ls` and `forward address`: the records the box's forward agents keep for a device.
type ForwardHost interface {
	// List reads the forward folder of a device ("" is the solo session). It removes what is stale: the record of an agent that
	// is gone and an ended note over an hour old, except one of the session that is up (session, "" when none is).
	List(ctx context.Context, device string) ForwardList
	// Address is the loopback address the device reaches its forwards at.
	Address(device string) string
}
