package ports

import (
	"context"

	"frostline/domain/model"
)

// PreparedHost is the host's share of a device's prepared devices (bet2, service/verbs/lifecycle/prepared.go): an app-launched
// fork of a device, frozen on a still first screen, that a flow's launchApp takes over in place of a relaunch.
type PreparedHost interface {
	// LiveHome lists the running device's live app home (PREFIX/Users/runner), read as a fork reads it (ForkSource.Hold) but
	// without holding the device.
	LiveHome(ctx context.Context, device model.DeviceID) (HomeListing, error)
	// StoreHome lists the home of a saved app-data store (STATE/appdata/KEY/BUNDLE/home): what a fork of it starts from.
	StoreHome(ctx context.Context, store StoreRef) (HomeListing, error)
	// Settle waits until the device's launch unit is still (its processes use almost no CPU), at most a bound of its own. It
	// reports whether the unit settled; a unit that never settles is not an error.
	Settle(ctx context.Context, device model.DeviceID) (bool, error)
	// Mark records in the device's own folder that the core prepared it for an app (bundle); Marked reads that record, and
	// Unmark removes it. Only a marked device's leftover saved data may be removed by the core.
	Mark(device, bundle string) error
	Marked(device, bundle string) bool
	Unmark(device string)
	// SaveAfterSwap names the app-data store the launch's teardown saves to (store; "" saves none) in the launch's host-owned
	// control folder (swap-appdata.json, which run.sh reads). run is the launch's run folder, as its session record names it.
	SaveAfterSwap(ctx context.Context, run model.GuestPath, store string) error
}

// HomeEntry is one entry of a home listing: its kind (HomeFile, HomeDir, HomeLink or HomeOther), a file's size and modification
// time, and a link's target.
type HomeEntry struct {
	Target  string
	Size    int64
	MtimeNS int64
	Kind    byte
}

// The kinds of a home entry.
const (
	HomeFile  byte = 'f'
	HomeDir   byte = 'd'
	HomeLink  byte = 'l'
	HomeOther byte = 's'
)

// HomeListing is the app's data in a home, by path relative to the home: its containers, app groups, keychains, documents and
// media, and what it stored in its scene, without what a launch remakes there (purgeable caches, the system's launch snapshots, the
// container manager's metadata, SQLite's shared-memory index files). The rest of the home is the system's own state, rewritten around every
// launch.
type HomeListing map[string]HomeEntry
