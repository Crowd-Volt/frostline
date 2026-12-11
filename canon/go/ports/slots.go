package ports

import "context"

// SlotRefusal is a team box saying a launch would get no device slot: which limit it is, the counts the box holds, and the devices the
// caller already runs. Message is the arbiter's own sentence for people (it names the limit).
type SlotRefusal struct {
	Message string
	// Scope is "member" (the caller's own cap), "box" (the cap of every member together), "memory" (the caller's memory share
	// holds no more devices) or "not-member" (the account is not on the team).
	Scope string
	// Devices are the names of the devices the caller runs now (internal chores left out).
	Devices  []string
	Held     int
	Slots    int
	BoxHeld  int
	BoxSlots int
	// Queued is how many launches wait in line on the box; Queueable says `up --queue` may wait in line instead of this refusal
	// (a cap or memory a device's end frees, not a cap of 0).
	Queued    int
	Queueable bool
}

// SlotGate is the question `up` asks before it does any work: could this account start one more device now? The enforcement stays
// where the supervisor is forked (the arbiter takes the slot under one lock); this is what lets a refusal come back at once instead
// of after the launch waited for a supervisor that never started. A box with no team, or one that cannot be asked, has room: the
// enforcement answers there.
type SlotGate interface {
	// Room is nil when a launch would get a slot, else why not.
	Room(ctx context.Context) (*SlotRefusal, error)
}

// PressureGate is a SlotGate that can also say what the caller's own memory slice reports (the arbiter's PSI summary): the
// plain warning line when the slice was held at its limit and stalled, "" when nothing is wrong (or nothing can be read). It is
// a warning for an `up` that succeeded, never a refusal.
type PressureGate interface {
	Pressure(ctx context.Context) (string, error)
}
