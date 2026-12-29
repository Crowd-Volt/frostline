package ports

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/model"
)

// FirstSleep is how long a start, a relaunch or the taking of a waiting device keeps it awake, whatever its idle time.
const FirstSleep = 45 * time.Second

// SleepState is a device that sleeps between calls (`up --sleep-idle S`): after how long without a call, and whether it sleeps now.
type SleepState struct {
	Since  time.Time // when it fell asleep; zero while it is awake
	Idle   time.Duration
	Asleep bool
}

// SleepingPauser is a DevicePauser whose host can let devices sleep between calls. sessions reads every session record.
type SleepingPauser interface {
	DevicePauser
	Sleeper(sessions func(ctx context.Context) (map[string]json.RawMessage, error)) DeviceSleeper
}

// DeviceSleeper is the host's side of a device that sleeps between calls. A sleeping device is paused as `device pause` pauses one
// (DevicePauser), with a mark beside it that says the core did it: the core wakes such a device by itself and never one a person paused.
type DeviceSleeper interface {
	// Sleepers are the devices up now whose session was asked to sleep ("" is the solo one): what a core that starts looks after.
	Sleepers(ctx context.Context) ([]model.DeviceID, error)
	// State is device's setting and whether it sleeps; ok false for a device that is not up or was not asked to sleep. An error is a
	// device whose record cannot be read: it may be up, and asleep.
	State(ctx context.Context, device model.DeviceID) (state SleepState, ok bool, err error)
	// PutToSleep says that when device stands still, the core did it and the next call ends it. An error is a device that nobody can tell
	// this of now.
	PutToSleep(ctx context.Context, device model.DeviceID) (bool, error)
	// KeptAwake is why device must run on though no call is on it, "" when it may sleep.
	KeptAwake(ctx context.Context, device model.DeviceID) string
	// Sleep pauses device and marks it asleep. A cancel of ctx gives up between two tries and leaves the device running.
	Sleep(ctx context.Context, device model.DeviceID) error
	// Wake resumes device when it is marked asleep, and takes the mark away; woke false: it was not asleep. After an error the mark is
	// still there, and the next Wake tries again.
	Wake(ctx context.Context, device model.DeviceID) (woke bool, err error)
	// Keep takes the mark away and leaves the device paused: a person paused it (`device pause`) while it slept.
	Keep(ctx context.Context, device model.DeviceID) error
}
