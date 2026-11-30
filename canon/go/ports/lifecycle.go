package ports

import (
	"context"
	"encoding/json"

	"frostline/domain/lifecycle"
	"frostline/domain/status"
)

// LifecycleHost is what the read verbs of the lifecycle family (apps, devices, ps) read from the host. Every answer comes from
// the core's own records or from host cgroups and /proc: nothing in the state tree a device can write is an authority.
type LifecycleHost interface {
	// Sessions is every stored session record, by store key, read at one moment.
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	// DeviceOwners is the owner of every device that has one.
	DeviceOwners(ctx context.Context) (map[string]string, error)
	// ClaimDevice records account as the owner of device when nothing owns it (one statement: another account's record is never
	// replaced) and answers whether account owns it afterwards.
	ClaimDevice(ctx context.Context, device, account string) (owned bool, err error)
	// RunOwners is the owner of every run that has one, by run id.
	RunOwners(ctx context.Context) (map[string]string, error)
	// Profiles are the kit's device profiles.
	Profiles() ([]status.Profile, error)
	// DeviceTypes are the device types `devices types` lists.
	DeviceTypes() ([]lifecycle.DeviceType, error)
	// Apps is the app registry as caller sees it.
	Apps(caller string) ([]lifecycle.App, error)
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
	// LaunchAlias is the internal and public name of the launch folder, "" when there is no alias.
	LaunchAlias() (internal, public string)
	// LocaleInstalled reports whether a caller's locale is installed (the marks it gets).
	LocaleInstalled(name string) bool
}
