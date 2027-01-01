package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"frostline/cli/servebox"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/status"
	"frostline/internal/kithome"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// LifecycleBook is the core's store as the lifecycle reads ask of it.
type LifecycleBook interface {
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	LiveSessions(ctx context.Context) (map[string]json.RawMessage, error)
	ports.AppBook
}

// Lifecycle is ports.LifecycleHost on a Linux host: the store for sessions, the kit and state folders for the rest.
type Lifecycle struct {
	// DevicesFile is the administrator's setting for the count of devices (load.DevicesFile when empty).
	DevicesFile string
	Book        LifecycleBook
	Home        string // the kit
	State       string // the state folder
	Locales     *Locales
	// Costs learns each app's device cost (nil: a book that keeps no costs); the core runs it (CostTracker.Run).
	Costs *CostTracker
	Roots ProcRoots
}

// NewLifecycle is the host the core hands the read verbs. A book that keeps app costs gets a cost tracker.
func NewLifecycle(book LifecycleBook, home, state string) *Lifecycle {
	l := &Lifecycle{Book: book, Home: home, State: state, Locales: NewLocales(), Roots: DefaultProcRoots()}
	if costs, ok := book.(CostBook); ok {
		l.Costs = &CostTracker{Book: costs, Sessions: book.Sessions, Roots: l.Roots, UID: uint32(os.Getuid())} // #nosec G115 -- a uid fits
	}
	return l
}

func (l *Lifecycle) agent() string { return statelayout.AgentRoot(l.State) }

// ServeWarning is what this account's serve warns about the address it listens on (servebox.Admin.ServeWarning), for doctor.
func (l *Lifecycle) ServeWarning() string {
	return (&servebox.Admin{}).ServeWarning(os.Getuid(), servebox.SystemInterfaces)
}

// CutInstall is whether the last install beside this core's kit was cut off, for doctor.
func (l *Lifecycle) CutInstall() (saw, fix string) { return kithome.CutInstall(l.Home) }

// Sessions implements ports.LifecycleHost.
func (l *Lifecycle) Sessions(ctx context.Context) (map[string]json.RawMessage, error) {
	docs, err := l.Book.Sessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("lifecycle: sessions: %w", err)
	}
	return docs, nil
}

// LiveSessions implements ports.LifecycleHost.
func (l *Lifecycle) LiveSessions(ctx context.Context) (map[string]json.RawMessage, error) {
	docs, err := l.Book.LiveSessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("lifecycle: live sessions: %w", err)
	}
	return docs, nil
}

// The verbs find these through ReadsOf: an up stamps the app's launch, a list that shows it unused the warning.
var _ ports.AppSeen = (*Lifecycle)(nil)

// The lifecycle family starts these with the core: the cost tracker, and on its tick the recordings that are due.
var (
	_ ports.HostWork   = (*Lifecycle)(nil)
	_ ports.DueStarter = (*Stopper)(nil)
)

// PutAppLaunched implements ports.AppSeen on the store.
func (l *Lifecycle) PutAppLaunched(ctx context.Context, entry string, at time.Time) error {
	if err := l.Book.PutAppLaunched(ctx, entry, at); err != nil {
		return fmt.Errorf("lifecycle: app launched: %w", err)
	}
	return nil
}

// AppLaunched implements ports.AppSeen on the store.
func (l *Lifecycle) AppLaunched(ctx context.Context, entry string) (time.Time, error) {
	at, err := l.Book.AppLaunched(ctx, entry)
	if err != nil {
		return time.Time{}, fmt.Errorf("lifecycle: app launched: %w", err)
	}
	return at, nil
}

// PutAppWarned implements ports.AppSeen on the store.
func (l *Lifecycle) PutAppWarned(ctx context.Context, entries []string, at time.Time) error {
	if err := l.Book.PutAppWarned(ctx, entries, at); err != nil {
		return fmt.Errorf("lifecycle: app warned: %w", err)
	}
	return nil
}

// Profiles implements ports.LifecycleHost.
func (l *Lifecycle) Profiles() ([]status.Profile, error) { return ReadProfiles(l.Home) }

// DeviceTypes implements ports.LifecycleHost.
func (l *Lifecycle) DeviceTypes() ([]lifecycle.DeviceType, error) { return ReadDeviceTypes(l.Home) }

// Apps implements ports.LifecycleHost.
func (l *Lifecycle) Apps() ([]lifecycle.App, error) {
	ctx, cancel := context.WithTimeout(context.Background(), appRecordTimeout)
	defer cancel()
	return ReadApps(ctx, l.Book, l.State)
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

// DeviceUsage implements ports.LifecycleHost: what one of the account's devices used (the core runs as the account).
func (l *Lifecycle) DeviceUsage(of lifecycle.UsageOf, now time.Time) *lifecycle.DeviceUsage {
	return NewUsage(l.State, l.Roots.Cgroup, uint32(os.Getuid())).Device(of, now) // #nosec G115 -- a uid fits
}

// Start implements ports.HostWork: the per-app cost tracker, in a goroutine of its own on ctx, and EACH on the same tick.
func (l *Lifecycle) Start(ctx context.Context, each func(ctx context.Context)) {
	if l.Costs != nil {
		go l.Costs.Run(ctx, each)
	}
}

// Price implements ports.AppPricer: the cost model's prediction for one active device of key (the prior without a book).
func (l *Lifecycle) Price(ctx context.Context, key load.Key) load.Prediction {
	if l.Costs == nil {
		return load.Predict(key, load.Figures{}, load.Basis{})
	}
	return l.Costs.Price(ctx, key)
}

// LoadSample implements ports.LoadSampler: the box and the account's own launch units over LoadWindow.
func (l *Lifecycle) LoadSample(ctx context.Context, units []load.Unit) (load.Sample, error) {
	r := &LoadReader{Roots: l.Roots, UID: uint32(os.Getuid())} // #nosec G115 -- a uid fits
	s, err := r.Sample(ctx, units)
	if err == nil && l.Costs != nil {
		l.Costs.Annotate(ctx, &s)
	}
	return s, err
}

// LoadNow implements ports.LoadSampler: LoadSample's reading with no window.
func (l *Lifecycle) LoadNow(ctx context.Context, units []load.Unit) (load.Sample, error) {
	r := &LoadReader{Roots: l.Roots, UID: uint32(os.Getuid())} // #nosec G115 -- a uid fits
	s, err := r.Instant(units)
	if err == nil && l.Costs != nil {
		l.Costs.Annotate(ctx, &s)
	}
	return s, err
}

// LocaleInstalled implements ports.LifecycleHost.
func (l *Lifecycle) LocaleInstalled(name string) bool { return l.Locales.Installed(name) }
