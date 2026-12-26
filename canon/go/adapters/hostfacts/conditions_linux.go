package hostfacts

import (
	"context"
	"path/filepath"

	"frostline/adapters/guest"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
)

// ConditionedDevice is what conditions need to know of a running device: its launch unit, the unit's cgroup folder, the folder of
// the state folder that holds the device's own (dn-...), and the lock a forward with a name holds the device's DNS socket under.
type ConditionedDevice struct {
	Unit, Cgroup, Space, Names string
	Scale                      int  // how many times slower than the box's its clocks run
	OwnLocalhost               bool // up --own-localhost
}

// ReadConditionedDevice reads it from the device's session record, never from anything the device can write.
func ReadConditionedDevice(ctx context.Context, state string, uid uint32, device model.DeviceID, book StateBook) (ConditionedDevice, error) {
	session, err := ReadControlSession(ctx, state, uid, device, book)
	if err != nil {
		return ConditionedDevice{}, ClassifyRead(err)
	}
	folder, err := NewForkSource(state, uid, book).unitDir(&session)
	if err != nil {
		return ConditionedDevice{}, err
	}
	resolved, err := filepath.EvalSymlinks(state)
	if err != nil {
		return ConditionedDevice{}, err //nolint:wrapcheck // it names the state folder
	}
	space, err := guest.DeviceFolder(model.NewHostPath(resolved), session.Prefix)
	if err != nil {
		return ConditionedDevice{}, err //nolint:wrapcheck // the door's own words
	}
	return conditioned(&session, folder, space, ForwardFolder(state, string(device))+"/names.lock"), nil
}

func conditioned(session *ControlSession, cgroup, space, names string) ConditionedDevice {
	return ConditionedDevice{Unit: session.Unit + ".service", Cgroup: cgroup, Space: space, Names: names,
		Scale: max(1, int(session.TimeScale)), OwnLocalhost: lifecycle.OwnLocalhost(session.Variant)}
}
