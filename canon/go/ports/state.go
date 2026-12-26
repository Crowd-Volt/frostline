package ports

import (
	"context"
	"encoding/json"
)

// Reader is the runtime's read-only side (ENGINE-DESIGN, ports.Runtime State): what only the device runtime can read of a device and
// its box, as the caller. A call changes nothing. One adapter (adapters/pyruntime) asks the Python runtime one typed request at a
// time; ports/fake.Runtime plays it. Each method is one question, so the device actor can later answer the cheap ones from its
// published snapshot without the verbs changing. A question the runtime refuses is a *StopFailure with the refusal as the CLI made it.
type Reader interface {
	// Status is what `status` reports from the runtime's own records beyond the host facts the core reads itself: the guest's frames,
	// the forwards, the shared cache and the background job, the launch's processes and mounts. The document is the runtime's to name
	// and the verb merges it over its own answer.
	Status(ctx context.Context, as RunAs) (Report, error)
	// Background is the background job and the shared cache.
	Background(ctx context.Context, as RunAs) (Background, error)
	// AppPID is the app's process id on the device, 0 when none runs.
	AppPID(ctx context.Context, as RunAs) (int, error)
	// Stats measures the device for seconds of wall time: the app's frame rate, what the screen showed, the memory and CPU of every
	// process. The document is the runtime's to name.
	Stats(ctx context.Context, as RunAs, seconds float64) (Report, error)
	// RunDone is whether a run has ended, as the caller may see it.
	RunDone(ctx context.Context, as RunAs, run string) (RunEnd, error)
	// Threads asks the device's supervisor for a snapshot of the threads and microthreads of the running session and waits at most
	// seconds for it. The document names the snapshot and what it found.
	Threads(ctx context.Context, as RunAs, seconds float64) (Report, error)
	// WayOut is for a disk with FREE bytes free on which a call asks to find WANT. It first clears old records, exactly as a launch
	// below its disk floor does and within the same limits, and then says what else of Frostline's can go, by name and size, or that
	// nothing can, and the step that makes the room.
	WayOut(ctx context.Context, as RunAs, free, want uint64) (WayOut, error)
	// Doctor is the compatibility report of one run, or the check of this machine, as the runtime's tools make it. The core has
	// already resolved the run (a run of the box's runs folder the caller may read) and decided the mode.
	Doctor(ctx context.Context, as RunAs, q *DoctorQuery) (Report, error)
}

// WayOut is the answer for a disk that is too full: Cleared names what went just now ("": nothing), Why says what else can go, Next
// is the step.
type WayOut struct {
	Cleared string `json:"cleared"`
	Why     string `json:"why"`
	Next    string `json:"next"`
	Hint    string `json:"hint"`
}

// DoctorQuery is one `doctor` call: the check of this machine takes no words.
type DoctorQuery struct{}

// Background is what the runtime knows of the box's shared-cache job: the job and the shared cache as documents the runtime names
// (`wait` reads them field by field and `status` shows them), whether the cache is admitted (nil on the lab route, which has none)
// and how many devices are up. An unclaimed warm-pool standby is no device up: Standbys counts those apart.
type Background struct {
	Ready     *bool
	Job       json.RawMessage
	Cache     json.RawMessage
	DevicesUp int
	Standbys  int
}

// RunEnd is a run's end as the runtime sees it. Stop is set, and nothing else, when the end can no longer be seen (the run has no
// session record): Stop.Message says why and Stop.Why names it.
type RunEnd struct {
	Stop *RunStop
	// Seen is what the runtime saw, each value as it printed it (a number is kept as written).
	Seen map[string]json.RawMessage
	Run  string
	Done bool
}

// RunStop is why a run's end cannot be seen.
type RunStop struct {
	Message string `json:"message"`
	Why     string `json:"why"`
}
