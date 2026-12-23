package hostfacts

import (
	"cmp"
	"context"
	"encoding/json"
	"path/filepath"
	"regexp"
	"sync"
	"time"

	"frostline/domain/load"
	"frostline/internal/sampler"
)

// CostEvery is how often the cost tracker samples each running device (DESIGN-density-6-admission §4: one sample a minute).
const CostEvery = time.Minute

// costMinGap is the shortest span a sample is taken over: a tick that comes early (a core restart, a test) waits for the next.
const costMinGap = 30 * time.Second

var (
	costBundleRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$`)
	costBuildRE  = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// CostBook is the per-app cost table (sqlite.Store).
type CostBook interface {
	AppCosts(ctx context.Context, bundle string) ([]load.KeptCost, error)
	SaveAppCost(ctx context.Context, k load.Key, f load.Figures) error
}

// CostTracker learns what a device of each app costs (DESIGN-density-6-admission PR 2): once a minute it reads every live
// device's launch unit (CPU used, CPU waited, anon memory), adds the minute to its app's figures in the CostBook, and keeps the
// minute for the load readout. A device's key is its app's bundle id and build digest from the core's own session record, and
// whether it started while the shared-cache build ran (sticky for the life of its unit). The runtime's own background devices
// are not learnt. It reads only the account's own app.slice counters.
type CostTracker struct {
	Book     CostBook
	Sessions func(ctx context.Context) (map[string]json.RawMessage, error)
	Now      func() time.Time
	marks    map[string]*costMark
	Roots    ProcRoots
	every    time.Duration // CostEvery, shorter in a test
	mu       sync.Mutex
	UID      uint32
}

// costMark is what the tracker holds of one unit between ticks.
type costMark struct {
	at     time.Time
	minute *load.Minute
	key    load.Key
	used   float64
	waited float64
	keyed  bool
}

// costSession is what the tracker reads of a session record.
type costSession struct {
	App struct {
		Bundle string `json:"bundle_id"`
		Build  string `json:"receipt_sha256"`
	} `json:"app"`
	Device string `json:"device"`
	ID     string `json:"id"`
	Unit   string `json:"unit"`
	State  string `json:"state"`
}

// Run ticks every CostEvery until ctx ends. ALSO is what else the core looks at then (nil: nothing).
func (t *CostTracker) Run(ctx context.Context, also func(ctx context.Context)) {
	sampler.Heartbeat(ctx, sampler.CostSample, cmp.Or(t.every, CostEvery), func() {
		t.Tick(ctx)
		if also != nil {
			also(ctx)
		}
	})
}

// Tick takes one sample of every live device and records it. A unit seen for the first time is only marked.
func (t *CostTracker) Tick(ctx context.Context) {
	docs, err := t.Sessions(ctx)
	if err != nil {
		return
	}
	devices, building := liveDevices(docs)
	now := t.now()
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.marks == nil {
		t.marks = map[string]*costMark{}
	}
	seen := map[string]bool{}
	for i := range devices {
		seen[devices[i].Unit] = true
		obs, key, ok := t.sample(&devices[i], now, building)
		if ok && key.Bundle != "" {
			t.learn(ctx, key, obs)
		}
	}
	for unit := range t.marks {
		if !seen[unit] {
			delete(t.marks, unit)
		}
	}
}

// liveDevices are the account's running devices with a launch unit, and whether the shared-cache build is live.
func liveDevices(docs map[string]json.RawMessage) (devices []costSession, building bool) {
	for _, raw := range docs {
		var s costSession
		if json.Unmarshal(raw, &s) != nil || (s.State != "ready" && s.State != "relaunching") || !launchUnitName.MatchString(s.Unit) {
			continue
		}
		switch load.RoleOf(s.Device, s.ID) {
		case load.RoleBuild:
			building = true
		case load.RoleDevice:
			devices = append(devices, s)
		case load.RolePass:
		}
	}
	return devices, building
}

// sample reads one unit, updates its mark and answers the minute since the last mark. OK says that the minute is one to learn from: not
// on a first sight, an early tick or an unreadable unit, and not the first minute, whose work is the start's and not use.
func (t *CostTracker) sample(s *costSession, now time.Time, building bool) (load.Observation, load.Key, bool) {
	dir := (&LoadReader{Roots: t.Roots, UID: t.UID}).unitDir(s.Unit)
	stat, err := readCapped(filepath.Join(dir, "cpu.stat"), loadFileLimit)
	if err != nil {
		return load.Observation{}, load.Key{}, false
	}
	used, _ := keyed(string(stat), "usage_usec")
	var waited float64
	if b, err := readCapped(filepath.Join(dir, "cpu.pressure"), loadFileLimit); err == nil {
		waited, _ = pressureTotal(string(b))
	}
	m := t.marks[s.Unit]
	if m == nil {
		m = &costMark{key: costKey(s, building), keyed: true}
		m.at, m.used, m.waited = now, used, waited
		t.marks[s.Unit] = m
		return load.Observation{}, load.Key{}, false
	}
	gap := now.Sub(m.at).Seconds()
	if gap < costMinGap.Seconds() || used < m.used || waited < m.waited {
		return load.Observation{}, load.Key{}, false
	}
	usedCores, waitCores := (used-m.used)/1e6/gap, (waited-m.waited)/1e6/gap
	obs := load.Observation{Cores: usedCores + waitCores, Active: usedCores >= load.ActiveCores, AnonBytes: unitAnon(dir)}
	first := m.minute == nil
	m.minute = &load.Minute{Asked: round2(obs.Cores), Used: round2(usedCores), Active: obs.Active}
	m.at, m.used, m.waited = now, used, waited
	return obs, m.key, !first
}

// costKey is a device's key from its session record: empty (not learnt) when the record names no well formed app.
func costKey(s *costSession, building bool) load.Key {
	if !costBundleRE.MatchString(s.App.Bundle) || !costBuildRE.MatchString(s.App.Build) {
		return load.Key{}
	}
	return load.Key{Bundle: s.App.Bundle, Build: s.App.Build, Uncached: building}
}

func unitAnon(dir string) int64 {
	b, err := readCapped(filepath.Join(dir, "memory.stat"), loadFileLimit)
	if err != nil {
		return 0
	}
	anon, _ := keyed(string(b), "anon")
	shmem, _ := keyed(string(b), "shmem")
	return int64(anon + shmem)
}

// learn adds one minute to a key's figures in the book. A book that cannot be read or written loses the minute.
func (t *CostTracker) learn(ctx context.Context, key load.Key, obs load.Observation) {
	kept, err := t.Book.AppCosts(ctx, key.Bundle)
	if err != nil {
		return
	}
	own, _ := load.BasisFrom(key, kept)
	_ = t.Book.SaveAppCost(ctx, key, own.Observe(obs))
}

// Annotate adds what the tracker knows to a load sample's device units: the app key, the prediction for one active device
// of that key, and the unit's last minute.
func (t *CostTracker) Annotate(ctx context.Context, s *load.Sample) {
	t.mu.Lock()
	marks := map[string]costMark{}
	for i := range s.Units {
		if m := t.marks[s.Units[i].Name]; m != nil {
			marks[s.Units[i].Name] = *m
		}
	}
	t.mu.Unlock()
	books := map[string][]load.KeptCost{}
	for i := range s.Units {
		u := &s.Units[i]
		m, ok := marks[u.Name]
		if !ok || u.Role != load.RoleDevice {
			continue
		}
		u.Minute = m.minute
		if m.key.Bundle == "" {
			continue
		}
		kept, read := books[m.key.Bundle]
		if !read {
			kept, _ = t.Book.AppCosts(ctx, m.key.Bundle)
			books[m.key.Bundle] = kept
		}
		key := m.key
		own, basis := load.BasisFrom(key, kept)
		p := load.Predict(key, own, basis)
		u.Key, u.Predicted = &key, &p
	}
}

// Price is what one active device of key costs, from the book (the prior for a key it has never seen, or an ill-formed one). A key
// that names no build is the app's newest one in the book.
func (t *CostTracker) Price(ctx context.Context, key load.Key) load.Prediction {
	if !costBundleRE.MatchString(key.Bundle) || key.Build != "" && !costBuildRE.MatchString(key.Build) {
		return load.Predict(key, load.Figures{}, load.Basis{})
	}
	kept, _ := t.Book.AppCosts(ctx, key.Bundle)
	if key.Build == "" && len(kept) > 0 {
		key.Build = kept[0].Key.Build
	}
	own, basis := load.BasisFrom(key, kept)
	return load.Predict(key, own, basis)
}

func (t *CostTracker) now() time.Time {
	if t.Now != nil {
		return t.Now()
	}
	return time.Now()
}
