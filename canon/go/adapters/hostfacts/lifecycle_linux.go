package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// LifecycleBook is the core's store as the lifecycle reads ask of it.
type LifecycleBook interface {
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	DeviceOwners(ctx context.Context) (map[string]string, error)
	ClaimDeviceOwner(ctx context.Context, device, owner string) (bool, error)
	RunOwners(ctx context.Context) (map[string]string, error)
	ports.AppBook
}

// Lifecycle is ports.LifecycleHost on a Linux host: the store for sessions and owners, the kit and state folders for the rest.
type Lifecycle struct {
	Book    LifecycleBook
	Home    string // the kit
	State   string // the state folder
	Locales *Locales
	Roots   ProcRoots
}

// NewLifecycle is the host the core hands the read verbs.
func NewLifecycle(book LifecycleBook, home, state string) *Lifecycle {
	return &Lifecycle{Book: book, Home: home, State: state, Locales: NewLocales(), Roots: DefaultProcRoots()}
}

func (l *Lifecycle) agent() string { return statelayout.AgentRoot(l.State) }

// Sessions implements ports.LifecycleHost.
func (l *Lifecycle) Sessions(ctx context.Context) (map[string]json.RawMessage, error) {
	docs, err := l.Book.Sessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("lifecycle: sessions: %w", err)
	}
	return docs, nil
}

// DeviceOwners implements ports.LifecycleHost.
func (l *Lifecycle) DeviceOwners(ctx context.Context) (map[string]string, error) {
	owners, err := l.Book.DeviceOwners(ctx)
	if err != nil {
		return nil, fmt.Errorf("lifecycle: device owners: %w", err)
	}
	return owners, nil
}

// ClaimDevice implements ports.LifecycleHost.
func (l *Lifecycle) ClaimDevice(ctx context.Context, device, account string) (bool, error) {
	owned, err := l.Book.ClaimDeviceOwner(ctx, device, account)
	if err != nil {
		return false, fmt.Errorf("lifecycle: claim device: %w", err)
	}
	return owned, nil
}

// RunOwners implements ports.LifecycleHost.
func (l *Lifecycle) RunOwners(ctx context.Context) (map[string]string, error) {
	owners, err := l.Book.RunOwners(ctx)
	if err != nil {
		return nil, fmt.Errorf("lifecycle: run owners: %w", err)
	}
	return owners, nil
}

// Profiles implements ports.LifecycleHost.
func (l *Lifecycle) Profiles() ([]status.Profile, error) { return ReadProfiles(l.Home) }

// DeviceTypes implements ports.LifecycleHost.
func (l *Lifecycle) DeviceTypes() ([]lifecycle.DeviceType, error) { return ReadDeviceTypes(l.Home) }

// Apps implements ports.LifecycleHost.
func (l *Lifecycle) Apps(caller string) ([]lifecycle.App, error) {
	ctx, cancel := context.WithTimeout(context.Background(), appRecordTimeout)
	defer cancel()
	return ReadApps(ctx, l.Book, l.State, caller)
}

// appRecordTimeout bounds the read of the registry's records (a busy database answers within its own busy timeout).
const appRecordTimeout = 10 * time.Second

// AppsDir implements ports.LifecycleHost.
func (l *Lifecycle) AppsDir() string { return filepath.Join(l.State, "apps") }

// DeviceProcs implements ports.LifecycleHost.
func (l *Lifecycle) DeviceProcs(ctx context.Context, sc lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) {
	return ReadDeviceProcs(ctx, l.Roots, sc.UIDs, sc.ServedUIDs, sc.AllServed, time.Now())
}

// HostCPUs implements ports.LifecycleHost.
func (l *Lifecycle) HostCPUs() []int { return HostCPUs(l.Roots) }

// Forwards implements ports.LifecycleHost.
func (l *Lifecycle) Forwards(device string) []lifecycle.Forward {
	dir := filepath.Join(l.agent(), "forward")
	if device != "" {
		dir = filepath.Join(l.agent(), "devices", device, "forward")
	}
	return ReadForwards(dir, l.Roots)
}

// BgFrozen implements ports.LifecycleHost.
func (l *Lifecycle) BgFrozen() *lifecycle.BgPause { return ReadBgFrozen(l.agent()) }

// LaunchAlias implements ports.LifecycleHost.
func (l *Lifecycle) LaunchAlias() (internal, public string) { return LaunchAlias(l.State) }

// LocaleInstalled implements ports.LifecycleHost.
func (l *Lifecycle) LocaleInstalled(name string) bool { return l.Locales.Installed(name) }
