package ports

import (
	"context"
	"errors"
	"time"

	"frostline/domain/conditions"
	"frostline/domain/model"
)

// ConditionsNow is what a device runs under.
type ConditionsNow struct {
	Since time.Time
	// Preset is nil when the device runs as normal.
	Preset *conditions.Preset
	// Ended says why the last conditions ended without being asked to ("" when they did not).
	Ended string
	// Outside are connections of the device that do not go through its conditions and run at full speed.
	Outside []string
	// Refused are the servers it could not reach under the conditions, and Ports the ones the conditions carry.
	Refused []conditions.Refused
	Ports   []int
	Carried ConditionsCarried
	Seed    uint64
	// CPUPercent is the cap the kernel enforces on the device now, in percent of one CPU (0: none).
	CPUPercent float64
}

// ConditionsCarried counts what went over the device's conditioned network since its conditions were first set.
type ConditionsCarried struct {
	Connections, Open, BytesDown, BytesUp, Packets, Lost, Refused, Lookups int64
}

// ErrConditionsNotMet is why a device could not be put under conditions; it then runs as normal. Its text is words for a person.
type ErrConditionsNotMet struct{ Why string }

func (e *ErrConditionsNotMet) Error() string { return e.Why }

// ErrConditionsUnknown says that no answer came in time: the request may be met yet.
var ErrConditionsUnknown = errors.New("the process that keeps the conditions did not answer in time")

// ErrNoConditions says this box cannot hold conditions (no systemd user manager).
var ErrNoConditions = errors.New("conditions are not available on this box")

// DeviceConditions puts a running device under conditions and gives it back. They end with the device.
type DeviceConditions interface {
	// Set puts preset in force (nil: as normal) and returns once it is, or once it could not be (*ErrConditionsNotMet).
	// ErrConditionsUnknown is neither.
	Set(ctx context.Context, device model.DeviceID, preset *conditions.Preset, seed uint64) (ConditionsNow, error)
	Now(ctx context.Context, device model.DeviceID) (ConditionsNow, error)
	// Own is the presets this account added, by name; Save adds or replaces one, Remove takes one away (false: there was none).
	Own(ctx context.Context) ([]conditions.Preset, error)
	Save(ctx context.Context, preset *conditions.Preset) error
	Remove(ctx context.Context, name string) (bool, error)
}
