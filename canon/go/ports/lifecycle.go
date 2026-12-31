package ports

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/capability"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/status"
)

// LifecycleHost is what the read verbs of the lifecycle family (apps, devices, ps) read from the host. Every answer comes from
// the core's own records or from host cgroups and /proc: nothing in the state tree a device can write is an authority.
type LifecycleHost interface {
	// Sessions is every stored session record, by store key, read at one moment.
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	// LiveSessions is Sessions without the records whose state is ended or failed.
	LiveSessions(ctx context.Context) (map[string]json.RawMessage, error)
	// Profiles are the kit's device profiles.
	Profiles() ([]status.Profile, error)
	// DeviceTypes are the device types `devices types` lists.
	DeviceTypes() ([]lifecycle.DeviceType, error)
	// Apps is the app registry as caller sees it.
	Apps() ([]lifecycle.App, error)
	// AppsDir is the registry folder.
	AppsDir() string
	// DeviceProcs are the processes of the cgroups scope names, grouped by the prefix of their launch.
	DeviceProcs(ctx context.Context, scope lifecycle.ProcScope) ([]lifecycle.DeviceProc, error)
	// HostCPUs are the CPUs a launch on this host may use.
	HostCPUs() []int
	// Forwards are the live forwards of a device ("" for the solo session).
	Forwards(device string) []lifecycle.Forward
	// BgFrozen is the background build's pause record, nil when there is none.
	BgFrozen() *lifecycle.BgPause
	// LocaleInstalled reports whether a caller's locale is installed (the marks it gets).
	LocaleInstalled(name string) bool
	// DeviceUsage is what one device used of the host (cpu, memory, time up), nil when nothing could be read.
	DeviceUsage(of lifecycle.UsageOf, now time.Time) *lifecycle.DeviceUsage
	// BoxFacts are the box facts the capability check reads (`doctor --requires`, `up --requires`), read now.
	BoxFacts() capability.Box
}

// LoadSampler is a host that can sample its load for doctor's readout (DESIGN-density-6-admission PR 1): the box's CPU, PSI and
// memory, and each given launch unit's use, over a short window. LoadNow is the same at once, with no window: what is read as a
// difference (the box's busy share, each unit's cores) is 0 in it.
type LoadSampler interface {
	LoadSample(ctx context.Context, units []load.Unit) (load.Sample, error)
	LoadNow(ctx context.Context, units []load.Unit) (load.Sample, error)
}

// DeviceCounter is a host that says how many devices one account may have up on it, read anew each time.
type DeviceCounter interface {
	MostDevices() load.Most
}

// AppPricer is a host that keeps the per-app cost model (DESIGN-density-6-admission PR 2): what one active device of an app
// costs, for admission to price a device before it starts.
type AppPricer interface {
	Price(ctx context.Context, key load.Key) load.Prediction
}

// WebGLSettings is each app's saved WebGL setting, by bundle id.
type WebGLSettings interface {
	// WebGLSetting is the app's setting; found is false for an app with none.
	WebGLSetting(bundleID string) (setting lifecycle.WebGLSetting, found bool)
	// LaunchWebGL says whether the launch whose run folder is run started with WebGL on; known is false when its record
	// cannot be read.
	LaunchWebGL(run string) (on, known bool)
	// LaunchUncached says that the launch in the systemd unit unit runs without iOS's shared cache; false when its record cannot
	// be read.
	LaunchUncached(unit string) bool
	// LaunchIgnoredWebGL says that the launcher of the launch whose run folder is run was asked for WebGL and left it out, because
	// the app does not link WebKit; false when its record cannot be read.
	LaunchIgnoredWebGL(run string) bool
	// SetWebGL saves the setting a caller's `up` gave, over whatever the app had.
	SetWebGL(bundleID string, on bool) error
}
