package ports

import (
	"context"
	"time"

	"frostline/domain/model"
)

// MemoryKill is what the host knows of a device the kernel ended at its memory ceiling: the device's unit is OOMPolicy=kill, so
// one process over the unit's memory.max ends every process of the device, and the session takes the out-of-memory reason.
type MemoryKill struct {
	// Ended is when the session ended (the record's `ended`); zero when the record has none.
	Ended time.Time
	// Session and App are the session's id and its app's name (the .app folder's or --name's), "" when the record has none.
	Session string
	App     string
	// Variant is the launch's variant, "+"-joined: which iOS the device ran (lifecycle.RuntimeWords).
	Variant string
	// Peak and Limit are the unit's memory.peak and memory.max in bytes, from the record its stop hook saved (unit-cgroup.json in
	// the session's own controller folder); 0 when it saved none. Kills is the kernel's oom_kill count there.
	Peak, Limit, Kills int64
}

// MemoryKills reads whether a device's session was ended at its memory ceiling.
type MemoryKills interface {
	// Killed is the kill of the device's current session record ("" is the solo one); killed is false when that session is live,
	// ended any other way, or there is none.
	Killed(ctx context.Context, device model.DeviceID) (kill MemoryKill, killed bool, err error)
}
