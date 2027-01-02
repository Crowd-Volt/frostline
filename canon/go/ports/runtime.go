package ports

import (
	"context"
	"encoding/json"
	"errors"
)

// Runtime is the one door from Go to the simulator runtime (ENGINE-DESIGN, ports.Runtime): what only the device runtime can do,
// its boot, its teardown and its reads. Everything else the core does is Go. One adapter (adapters/pyruntime) implements it by
// asking the Python runtime for one typed request at a time; ports/fake.Runtime plays it without a lab. The method sets are
// phases because the verbs decide between them (the wait for a supervisor, the stored session, the record of who stopped it): a
// phase is one typed request and one typed answer, never a command line and never a map.
type Runtime interface {
	Booter
	RuntimeJobs
	Reader
}

// RunAs is on which device a runtime call runs: the device ("" is the solo one), the environment the caller's call carried, and the
// gates the runtime applies itself.
type RunAs struct {
	Env    map[string]string
	Device string // "" is the caller's own default device, or the solo device when Solo says so
	// Solo names the box's solo session when Device is "": a stop's scope decides it (`down`); a launch never asks for it.
	Solo bool
	// RunOwnerOnly is a Code Mode call's mark: the step answers as a run's (IN_RUN). The core checked, before the step, that the
	// device is the run's session's to reach (service/custody.go); the runtime checks nothing again.
	RunOwnerOnly bool
}

// Report is a document the runtime composes of what it did (the phases of a launch, the leftovers of a teardown) and the verb
// forwards to the caller as the answer. The verb reads only the fields its own decisions need, through the typed values that carry
// it; the rest is the runtime's to name.
type Report map[string]json.RawMessage

// Booter is the runtime's part of `up` and `relaunch`: the device's locks and capacity, the app's staging, the supervisor's start,
// the runner's request. The verb installs an uploaded app, waits for the launch and answers.
type Booter interface {
	// Admit is the device check the CLI makes before any command (the caller's own device, a slot another may claim): nothing has
	// changed when it refuses.
	Admit(ctx context.Context, as RunAs, spec *BootSpec) error
	// Boot configures, reserves and stages the launch and starts its supervisor.
	Boot(ctx context.Context, as RunAs, spec *BootSpec) (Launch, error)
	// Settle is the answer of a launch that was waited for: whether its supervisor still ran when the wait ended and the reads that
	// wait ignored. It answers `up`, or fails with the launch's failure.
	Settle(ctx context.Context, as RunAs, spec *BootSpec, launch *Launch, seen Observed) (Report, error)
	// Relaunch restarts the app of the live session: the runner's request, the wait for the new generation, the record settled.
	Relaunch(ctx context.Context, as RunAs, spec *RelaunchSpec) (Report, error)
}

// StepsAhead is a Booter whose next step can stand ready before it is asked for: loaded, without a request, and good for the
// one call with the same device and environment.
type StepsAhead interface {
	// Prepare has n steps of `up` ready for as.
	Prepare(as RunAs, n int)
	// Dismiss ends those of as that nobody asked.
	Dismiss(as RunAs)
}

// BootArg is one launch argument: verbatim text, or the name of a launch secret whose value the runtime reads (BootSpec.Secrets).
type BootArg struct {
	Text   *string
	Secret *string
}

// MarshalJSON writes the text as a string and a secret as {"secret": NAME}.
func (a BootArg) MarshalJSON() ([]byte, error) {
	switch {
	case a.Text != nil && a.Secret == nil:
		return json.Marshal(a.Text)
	case a.Secret != nil && a.Text == nil:
		return json.Marshal(map[string]string{"secret": *a.Secret})
	}
	return nil, errors.New("a launch argument is text or one secret name")
}

// BootSpec is one `up`: the app and the launch's options, as typed values. A nil option is the runtime's default.
type BootSpec struct {
	AppArg       []BootArg `json:"app_arg,omitempty"`
	FixtureRoute []string  `json:"fixture_route,omitempty"`
	// StartedBy is who asked for the launch, which its record keeps for the next one who finds the device there. The core sets it.
	StartedBy *Starter `json:"started_by,omitempty"`
	// AppPath is the registry app a member's uploaded folder was installed as (the verb filed it under the caller's name).
	AppPath string `json:"app_path,omitempty"`
	// AppBuild is the build that was filed there for this launch (AppAdded.Build): the runtime starts that one or refuses.
	AppBuild string `json:"app_build,omitempty"`
	// AppCopy is the copy that another launch made of the app at AppPath, AppReceipt the sha256 of its receipt: a fork, or a device
	// that starts again, runs that very build, whatever is filed at AppPath now. The runtime refuses when it is gone.
	AppCopy         string   `json:"app_copy,omitempty"`
	AppReceipt      string   `json:"app_receipt,omitempty"`
	App             *string  `json:"app,omitempty"`
	Appearance      *string  `json:"appearance,omitempty"`
	AppLogs         *bool    `json:"app_logs,omitempty"`
	AutoAllowAlerts *bool    `json:"auto_allow_alerts,omitempty"`
	ClearState      *bool    `json:"clear_state,omitempty"`
	Cpus            *string  `json:"cpus,omitempty"`
	Deadline        *float64 `json:"deadline,omitempty"`
	Dev             *bool    `json:"dev,omitempty"`
	DeviceType      *string  `json:"device_type,omitempty"`
	Ephemeral       *bool    `json:"ephemeral,omitempty"`
	ExecHost        *bool    `json:"exec_host,omitempty"`
	Force           *bool    `json:"force,omitempty"` // the keychain words' own --force (with ClearState)
	FromDevice      *string  `json:"from_device,omitempty"`
	Idle            *string  `json:"idle,omitempty"`
	KeepKeychain    *bool    `json:"keep_keychain,omitempty"`
	Keychain        *bool    `json:"keychain,omitempty"`
	Label           *string  `json:"label,omitempty"`
	Language        *string  `json:"language,omitempty"`
	Locale          *string  `json:"locale,omitempty"`
	Location        *string  `json:"location,omitempty"`
	Minutes         *int64   `json:"minutes,omitempty"`
	Name            *string  `json:"name,omitempty"`
	NoRecipe        *bool    `json:"no_recipe,omitempty"`
	NoWait          *bool    `json:"no_wait,omitempty"`
	NoWarm          *bool    `json:"no_warm,omitempty"`
	Posture         *string  `json:"posture,omitempty"`
	Profile         *string  `json:"profile,omitempty"`
	Queue           *int64   `json:"queue,omitempty"` // up --queue: seconds to wait in line for a team box's device slot
	Scale           *int64   `json:"scale,omitempty"`
	Sigtrace        *bool    `json:"sigtrace,omitempty"`
	Slots           *int64   `json:"slots,omitempty"`
	Standby         *bool    `json:"standby,omitempty"`
	StandbyIdle     *string  `json:"standby_idle,omitempty"`
	StatusBar941    *bool    `json:"status_bar_941,omitempty"`
	StatusBarTime   *string  `json:"status_bar_time,omitempty"`
	TakeOverData    *string  `json:"take_over_data,omitempty"`
	Target          *string  `json:"target,omitempty"`
	TimeScale       *int64   `json:"time_scale,omitempty"`
	Timeout         *float64 `json:"timeout,omitempty"`
	Timezone        *string  `json:"timezone,omitempty"`
	Date            *string  `json:"date,omitempty"`
	UITimeout       *float64 `json:"ui_timeout,omitempty"`
	Variant         *string  `json:"variant,omitempty"`
	// Runtime is the setup key of the opt-in runtime `up --runtime` admitted (the launch's runtime.<key> token); nil: the default.
	Runtime *string `json:"runtime,omitempty"`
	// OwnLocalhost: the launch has a localhost of its own (its ownlocalhost token, frostline_config.own_localhost). MachineLocalhost: it has
	// the machine's although the account asks for one of its own for every launch.
	OwnLocalhost     *bool `json:"own_localhost,omitempty"`
	MachineLocalhost *bool `json:"machine_localhost,omitempty"`
	// InstantNavigation keeps the backlight level at 0, so pushes, pops and zooms land at once (the launch's instantnav token).
	InstantNavigation *bool `json:"instant_navigation,omitempty"`
	// Launch is the launch token of the agent session's claim this launch settles, which the runtime writes into the run's record
	// (#2089); the core sets it, never a caller's words, and "" is none.
	Launch string `json:"launch,omitempty"`
	// Say is told each line the runtime has for the person who waits while Boot runs (an up that waits in line), as it says it;
	// nil hears none. Boot calls it from one goroutine and never after it returned.
	Say func(line string) `json:"-"`
	// Secrets are the launch secrets by name, handed to the runtime once for the launch's --secret-env and --secret-arg. They are
	// never a command line and never logged.
	Secrets   map[string]string `json:"secrets,omitempty"`
	SecretEnv []string          `json:"secret_env,omitempty"`
	// RecipeReadOnly says the launch replays the app's saved launch options but never replaces them: a script's or an agent's up
	// (a run-owner-only call, SEC-2758 O4). The core sets it, never a caller's words.
	RecipeReadOnly bool `json:"recipe_read_only,omitempty"`
	// StandsIn says the launch starts what stands in for a device (its fork, its restart, the Safari that takes its place): its words say
	// whose localhost that device had, and they are nobody's word about the app. The core sets it, never a caller's words.
	StandsIn bool `json:"stands_in,omitempty"`
}

// Starter is who started a device: an agent by its client's name and its project, or a shell by its folder ("" when nobody knows it).
type Starter struct {
	Agent   string `json:"agent,omitempty"`
	Project string `json:"project,omitempty"`
	Folder  string `json:"folder,omitempty"`
}

// RelaunchSpec is one `relaunch`.
type RelaunchSpec struct {
	App        *string  `json:"app,omitempty"`
	ClearState *bool    `json:"clear_state,omitempty"`
	Deadline   *float64 `json:"deadline,omitempty"`
	Timeout    *float64 `json:"timeout,omitempty"`
	Until      *string  `json:"until,omitempty"`
	AppPath    string   `json:"app_path,omitempty"`
	AppBuild   string   `json:"app_build,omitempty"` // as BootSpec's
}

// Launch is a started launch, or the whole answer of one that ended there (a standby claimed, the app already running, a launch
// asked not to wait). Token is the runtime's own continuation of the launch: Settle hands it back and nothing in Go reads it.
type Launch struct {
	// Done is the whole answer when the launch ended at Boot; nil when Settle is still to come.
	Done    Report
	Session string
	// Device is the device the launch took ("" for the solo one); `--device auto` is resolved here.
	Device  string
	Token   json.RawMessage
	WaitS   float64
	PID     int
	Standby bool
	// Uncached is a launch that runs without the shared cache (a first launch on a box, or one the cache refused): several times
	// slower, so the progress line says so.
	Uncached bool
}

// Observed is what the verb's wait saw of a launch: whether its supervisor still ran when the wait ended, and the reads the wait
// ignored (name -> count).
type Observed struct {
	Transient map[string]int
	Running   bool
}

// WarmSpec is what `add` leaves to the launch machinery once an app is filed: its path and name, its bundle id, and whether its
// first (warm-up) launch is asked for (not with --no-warm). OwnLocalhost: the launch that files the app gives it a localhost of its own, so
// the launches that Frostline makes of it by itself do too.
type WarmSpec struct {
	Path         string
	Name         string
	BundleID     string
	Warm         bool
	OwnLocalhost bool
}

// AppWarmer is the runtime's warm-up of a filed app: one warm-up launch and the LaunchServices prep, answered as the "warm" and
// "ls_prep" documents.
type AppWarmer interface {
	WarmApp(ctx context.Context, as RunAs, spec *WarmSpec) (Report, error)
}

// DeviceSettings is the runtime's part of `device appearance` and `device rotate`: it asks the device's host, through the injector,
// for the style or the orientation and waits for the app to take it. The core checked before it asks that the caller may reach the
// device (service/custody.go); the runtime checks nothing again.
type DeviceSettings interface {
	// Appearance sets light or dark; wait is how long the app may take to apply it, as `--wait` takes it ("": the runtime's
	// default).
	Appearance(ctx context.Context, as RunAs, style, wait string) (Report, error)
	// Rotate sets the device orientation: a name (portrait, landscape-left, ...) or UIDeviceOrientation 1..6.
	Rotate(ctx context.Context, as RunAs, orientation string) (Report, error)
}
