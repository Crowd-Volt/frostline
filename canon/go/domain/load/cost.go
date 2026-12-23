package load

import "math"

// The per-app cost model (DESIGN-density-6-admission §4, PR 2 of 3): what a device of one app costs, learnt from one sample a
// minute per running device and kept per box. Admission (PR 3) predicts a new device's cost from it; PR 2 only shows it.
const (
	// HostShare is the host-side work an active device asks beyond its own unit (the flow worker, the core, darlingserver
	// threads outside the unit). MEASURED at N=8: 6.32 busy cores, 4.67 of them in the 8 units: ~0.21 each.
	HostShare = 0.21
	// UnitPrior is an unknown app's active cost in its unit: ActivePrior less HostShare.
	UnitPrior = ActivePrior - HostShare
	// AnonPrior is an unknown app's anon memory: conservative over the measured 0.40 (ParityLab) and 0.68 GiB (Bluesky).
	AnonPrior = 1.5 * gib
	// UncachedAnon and UncachedCPU price a device started while the shared cache builds (MEASURED, lab 10, the same 8
	// devices in and after the window: anon 1.9 / 2.6 GiB against 0.40 / 0.68, throughput 4,552 against 6,114 steps/h/vCPU).
	// UncachedAnonPrior is the larger app's measured figure, for an app never seen uncached nor cached.
	UncachedAnon      = 3.8
	UncachedCPU       = 1.35
	UncachedAnonPrior = 2.6 * gib
	// PriorWeight is how many samples the prior counts as: after 10 active minutes an app's own figures carry 5/6 of the
	// estimate. A previous build's figures count at half their samples, at most PriorWeight*2.
	PriorWeight = 2.0
	// MinAlpha is the EWMA's floor: the first samples average, then the last ~10 minutes weigh most.
	MinAlpha = 0.1
	// AnonRise and AnonFall are how much of the way one sample moves the memory figure, up and down: a device that the kernel ends
	// costs a person more than one device fewer.
	AnonRise = 0.5
	AnonFall = 0.02
)

// Key is what a device's cost is kept by: the app's bundle id and build digest (its receipt), and whether it started
// without the shared cache.
type Key struct {
	Bundle   string `json:"bundle_id"`
	Build    string `json:"build"`
	Uncached bool   `json:"uncached,omitempty"`
}

// Figures are one key's learnt costs: EWMAs of the cores asked while active and while idle, and the anon memory (it rises fast and
// falls slowly), with how many samples each has.
type Figures struct {
	ActiveCores float64 `json:"active_cores"`
	IdleCores   float64 `json:"idle_cores"`
	AnonBytes   float64 `json:"anon_bytes"`
	ActiveN     int     `json:"active_samples"`
	IdleN       int     `json:"idle_samples"`
	AnonN       int     `json:"anon_samples"`
}

// Observation is one device's minute: the cores it asked (used plus waited: a device under contention uses less than it
// asks, so use alone would learn the box's load as the app's cost), whether it was active, and its anon memory.
type Observation struct {
	Cores     float64
	AnonBytes int64
	Active    bool
}

// Observe adds one minute to the figures. Memory is learned from the minutes in which the app did something: a device that waits on
// its start screen says little about what the app takes in use, so an idle minute only ever raises the figure, and an app that never
// did anything stays at the prior.
func (f Figures) Observe(o Observation) Figures {
	if o.Active {
		f.ActiveN++
		f.ActiveCores = ewma(f.ActiveCores, o.Cores, f.ActiveN)
	} else {
		f.IdleN++
		f.IdleCores = ewma(f.IdleCores, o.Cores, f.IdleN)
	}
	if o.AnonBytes > 0 && (o.Active || f.AnonN > 0 && float64(o.AnonBytes) > f.AnonBytes) {
		f.AnonN++
		f.AnonBytes = memory(f.AnonBytes, float64(o.AnonBytes), f.AnonN)
	}
	return f
}

func ewma(old, v float64, n int) float64 {
	return old + max(1/float64(n), MinAlpha)*(v-old)
}

func memory(old, v float64, n int) float64 {
	switch {
	case n == 1:
		return v
	case v > old:
		return old + AnonRise*(v-old)
	default:
		return old + AnonFall*(v-old)
	}
}

// anonWeight is how many samples the memory figure counts as: no more than the app was seen in use. Rows kept by an older core also
// learned memory from idle minutes.
func (f Figures) anonWeight() float64 { return float64(min(f.AnonN, f.ActiveN)) }

// Source says what a prediction stands on.
type Source string

// The sources: the key's own samples (blended with what stood before them), a previous build of the app, the cached figures
// of the same build scaled for no cache, or the box's prior.
const (
	FromApp           Source = "app"
	FromPreviousBuild Source = "previous build"
	FromCached        Source = "cached figures, scaled"
	FromPrior         Source = "prior"
)

// Prediction is what one device of a key is expected to cost while active: cores asked in its unit and from the host, and
// anon memory.
type Prediction struct {
	Source      Source  `json:"source"`
	UnitCores   float64 `json:"unit_cores"`
	DemandCores float64 `json:"demand_cores"`
	AnonBytes   int64   `json:"anon_bytes"`
	Samples     int     `json:"active_samples"`
}

// Basis is what a key's own figures are blended with: the previous build's figures, and for an uncached key the cached
// figures of the same build. Either may be nil.
type Basis struct {
	Previous *Figures
	Cached   *Figures
}

// Predict blends a key's own figures with what stood before them: for an uncached key the same build's cached figures scaled
// by UncachedCPU / UncachedAnon, else a previous build at half weight, else the prior. The base counts as PriorWeight samples
// (a previous build as half its own, at most 2*PriorWeight); the key's own samples count as themselves.
func Predict(key Key, own Figures, b Basis) Prediction {
	cores, anon, wCores, wAnon, src := base(key, b)
	p := Prediction{Source: src, Samples: own.ActiveN}
	p.UnitCores = round2(blend(own.ActiveCores, float64(own.ActiveN), cores, wCores))
	p.AnonBytes = roundMiB(blend(own.AnonBytes, own.anonWeight(), anon, wAnon))
	if own.ActiveN > 0 {
		p.Source = FromApp
	}
	p.DemandCores = round2(p.UnitCores + HostShare)
	return p
}

func base(key Key, b Basis) (cores, anon, wCores, wAnon float64, src Source) {
	cores, anon, wCores, wAnon, src = UnitPrior, AnonPrior, PriorWeight, PriorWeight, FromPrior
	if key.Uncached {
		cores, anon = UnitPrior*UncachedCPU, UncachedAnonPrior
	}
	switch {
	case key.Uncached && b.Cached != nil && b.Cached.ActiveN > 0:
		cores, src = b.Cached.ActiveCores*UncachedCPU, FromCached
		if b.Cached.AnonN > 0 {
			anon = blend(b.Cached.AnonBytes*UncachedAnon, b.Cached.anonWeight(), UncachedAnonPrior, PriorWeight)
		}
	case b.Previous != nil && b.Previous.ActiveN > 0:
		cores, src = b.Previous.ActiveCores, FromPreviousBuild
		wCores = math.Min(float64(b.Previous.ActiveN)/2, 2*PriorWeight)
		if b.Previous.AnonN > 0 {
			anon = blend(b.Previous.AnonBytes, b.Previous.anonWeight(), AnonPrior, PriorWeight) // as that build itself is judged
			wAnon = math.Min(b.Previous.anonWeight()/2, 2*PriorWeight)
		}
	}
	return cores, anon, wCores, wAnon, src
}

func blend(own, n, prior, w float64) float64 {
	if n+w == 0 {
		return prior
	}
	return (own*n + prior*w) / (n + w)
}

// KeptCost is one stored row: a key's figures and when they were last updated (Unix ms).
type KeptCost struct {
	Key     Key
	Figures Figures
	Updated int64
}

// BasisFrom picks, from an app's kept rows (newest first), the key's own figures and what they blend with: the newest other
// build's cached figures, and for an uncached key the same build's cached figures.
func BasisFrom(key Key, kept []KeptCost) (own Figures, b Basis) {
	for i := range kept {
		k := kept[i]
		switch {
		case k.Key == key:
			own = k.Figures
		case key.Uncached && !k.Key.Uncached && k.Key.Build == key.Build:
			b.Cached = &kept[i].Figures
		case !k.Key.Uncached && k.Key.Build != key.Build && b.Previous == nil:
			b.Previous = &kept[i].Figures
		}
	}
	return own, b
}
