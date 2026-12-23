package load

import (
	"math"
	"testing"
)

func near(a, b, tol float64) bool { return math.Abs(a-b) <= tol }

// An unknown app is the prior: 0.58 core in its unit plus 0.21 from the host = the measured 0.79, and 1.5 GiB of anon.
func TestAnUnknownAppIsThePrior(t *testing.T) {
	p := Predict(Key{Bundle: "a", Build: "1"}, Figures{}, Basis{})
	if p.Source != FromPrior || p.UnitCores != 0.58 || p.DemandCores != ActivePrior || p.AnonBytes != int64(AnonPrior) || p.Samples != 0 {
		t.Fatalf("%+v", p)
	}
}

// The first samples average; after ten active minutes the app's own figure carries 5/6 of the estimate, and the EWMA then
// follows the last ~10 minutes.
func TestTheAppsOwnFiguresTakeOverFromThePrior(t *testing.T) {
	var f Figures
	for range 10 {
		f = f.Observe(Observation{Cores: 0.30, AnonBytes: 400 << 20, Active: true})
	}
	if f.ActiveN != 10 || !near(f.ActiveCores, 0.30, 1e-9) || !near(f.AnonBytes, 400<<20, 1) {
		t.Fatalf("%+v", f)
	}
	p := Predict(Key{Bundle: "a", Build: "1"}, f, Basis{})
	if want := (0.30*10 + 0.58*2) / 12; p.Source != FromApp || !near(p.UnitCores, want, 0.006) {
		t.Fatalf("unit cores %v, want ~%v (%+v)", p.UnitCores, want, p)
	}
	for range 30 { // the app got heavier: the EWMA follows
		f = f.Observe(Observation{Cores: 0.90, Active: true})
	}
	if f.ActiveCores < 0.85 {
		t.Fatalf("after 30 heavier minutes the EWMA is %v", f.ActiveCores)
	}
}

// Idle minutes are kept apart from active ones: an idle device never pulls the active cost down.
func TestIdleMinutesDoNotLowerTheActiveCost(t *testing.T) {
	f := Figures{}.Observe(Observation{Cores: 0.6, Active: true})
	for range 50 {
		f = f.Observe(Observation{Cores: 0.02})
	}
	if f.ActiveCores != 0.6 || f.ActiveN != 1 || f.IdleN != 50 || !near(f.IdleCores, 0.02, 1e-9) {
		t.Fatalf("%+v", f)
	}
}

// An app that waits on its start screen is not learned as a small one: idle minutes raise the memory figure and never lower it.
func TestIdleMinutesOnlyRaiseTheMemory(t *testing.T) {
	key, f := Key{Bundle: "a", Build: "1"}, Figures{}
	for range 120 {
		f = f.Observe(Observation{Cores: 0.01, AnonBytes: 300 << 20})
	}
	if p := Predict(key, f, Basis{}); f.AnonN != 0 || p.AnonBytes != int64(AnonPrior) {
		t.Fatalf("two hours on the start screen: %+v from %+v", p, f)
	}
	for range 10 {
		f = f.Observe(Observation{Cores: 0.5, AnonBytes: 1200 << 20, Active: true})
	}
	for range 120 {
		f = f.Observe(Observation{Cores: 0.01, AnonBytes: 300 << 20})
	}
	if f.AnonN != 10 || !near(f.AnonBytes, 1200<<20, 1) {
		t.Fatalf("idle minutes lowered it: %+v", f)
	}
	if f = f.Observe(Observation{Cores: 0.01, AnonBytes: 2400 << 20}); f.AnonN != 11 || f.AnonBytes <= 1200<<20 {
		t.Fatalf("an idle device that holds more was not learned: %+v", f)
	}
	old := Figures{ActiveCores: 0.5, ActiveN: 1, IdleN: 300, AnonBytes: 300 << 20, AnonN: 301} // kept by a core that learned from idle minutes
	if p := Predict(key, old, Basis{}); p.AnonBytes < 1100<<20 {
		t.Fatalf("300 idle minutes count as use: %+v", p)
	}
}

// The memory figure rises fast and falls slowly, so that an app is not judged light because most of its devices, or its last hour,
// were. MiB; one look a minute, all in use.
func TestTheMemoryFigureRisesFastAndFallsSlowly(t *testing.T) {
	learn := func(f Figures, times int, looks ...int64) Figures {
		for range times {
			for _, mib := range looks {
				f = f.Observe(Observation{Cores: 0.5, AnonBytes: mib << 20, Active: true})
			}
		}
		return f
	}
	judged := func(f Figures) int64 { return Predict(Key{Bundle: "a", Build: "1"}, f, Basis{}).AnonBytes >> 20 }
	for _, c := range []struct {
		name     string
		f        Figures
		min, max int64
	}{
		{"half an hour at 1200, then thirty light looks", learn(learn(Figures{}, 30, 1200), 30, 300), 790, 900},
		{"five devices at once, one at 2000 and four at 300", learn(Figures{}, 60, 2000, 300, 300, 300, 300), 1700, 2000},
		{"an hour at 400, then five looks at 2000", learn(learn(Figures{}, 60, 400), 5, 2000), 1900, 2000},
		{"an hour at 2000, then four hours at 400", learn(learn(Figures{}, 60, 2000), 240, 400), 400, 425},
	} {
		if got := judged(c.f); got < c.min || got > c.max {
			t.Errorf("%s: judged at %d MiB, want %d to %d", c.name, got, c.min, c.max)
		}
	}
}

// A new build starts from the previous build's figures at half their samples (here 40 samples count as 2*PriorWeight = 4).
func TestANewBuildStartsFromThePreviousBuild(t *testing.T) {
	prev := Figures{ActiveCores: 0.40, ActiveN: 40, AnonBytes: 600 << 20, AnonN: 40}
	p := Predict(Key{Bundle: "a", Build: "2"}, Figures{}, Basis{Previous: &prev})
	if p.Source != FromPreviousBuild || p.UnitCores != 0.40 || p.AnonBytes != Predict(Key{Bundle: "a", Build: "1"}, prev, Basis{}).AnonBytes {
		t.Fatalf("%+v", p)
	}
	own := Figures{ActiveCores: 0.70, ActiveN: 4}
	if q := Predict(Key{Bundle: "a", Build: "2"}, own, Basis{Previous: &prev}); q.UnitCores != 0.55 || q.Source != FromApp {
		t.Fatalf("4 own samples at 0.70 against the previous build's 0.40 counting as 4: %+v", q)
	}
	once := Figures{ActiveCores: 0.40, ActiveN: 1, AnonBytes: 300 << 20, AnonN: 1} // one look at a build says as little to the next one
	if q := Predict(Key{Bundle: "a", Build: "2"}, Figures{}, Basis{Previous: &once}); q.AnonBytes>>20 != 1124 {
		t.Fatalf("after a build that was seen in use for one minute at 300 MiB: %+v", q)
	}
}

// A device started while the shared cache builds is priced from the same build's cached figures, scaled by the measured
// ratios; with none, from the uncached prior (the larger measured app's 2.6 GiB).
func TestAnUncachedDeviceIsPricedFromTheCachedFigures(t *testing.T) {
	cached := Figures{ActiveCores: 0.50, ActiveN: 20, AnonBytes: 680 << 20, AnonN: 20}
	p := Predict(Key{Bundle: "b", Build: "1", Uncached: true}, Figures{}, Basis{Cached: &cached})
	if p.Source != FromCached || p.UnitCores != 0.68 || !near(float64(p.AnonBytes), (680<<20*UncachedAnon*20+UncachedAnonPrior*2)/22, 1<<20) {
		t.Fatalf("%+v", p)
	}
	once := Figures{ActiveCores: 0.50, ActiveN: 1, AnonBytes: 300 << 20, AnonN: 1} // one look at 300 MiB does not make it a light app
	if r := Predict(Key{Bundle: "b", Build: "1", Uncached: true}, Figures{}, Basis{Cached: &once}); r.AnonBytes>>20 != 2155 {
		t.Fatalf("after one look with the shared cache: %d MiB", r.AnonBytes>>20)
	}
	q := Predict(Key{Bundle: "b", Build: "1", Uncached: true}, Figures{}, Basis{})
	if q.Source != FromPrior || q.AnonBytes != roundMiB(UncachedAnonPrior) || q.UnitCores != round2(UnitPrior*UncachedCPU) {
		t.Fatalf("%+v", q)
	}
}

// From an app's kept rows (newest first) a key finds its own figures, the newest other cached build, and for an uncached key
// the same build's cached figures; an uncached row is never a previous build.
func TestBasisFromKeptRows(t *testing.T) {
	kept := []KeptCost{
		{Key: Key{Bundle: "a", Build: "3", Uncached: true}, Figures: Figures{ActiveN: 1}},
		{Key: Key{Bundle: "a", Build: "3"}, Figures: Figures{ActiveN: 2}},
		{Key: Key{Bundle: "a", Build: "2", Uncached: true}, Figures: Figures{ActiveN: 30}},
		{Key: Key{Bundle: "a", Build: "2"}, Figures: Figures{ActiveN: 20}},
		{Key: Key{Bundle: "a", Build: "1"}, Figures: Figures{ActiveN: 10}},
	}
	own, b := BasisFrom(Key{Bundle: "a", Build: "3", Uncached: true}, kept)
	if own.ActiveN != 1 || b.Cached == nil || b.Cached.ActiveN != 2 || b.Previous == nil || b.Previous.ActiveN != 20 {
		t.Fatalf("own %+v basis %+v", own, b)
	}
	own, b = BasisFrom(Key{Bundle: "a", Build: "4"}, kept)
	if own.ActiveN != 0 || b.Cached != nil || b.Previous == nil || b.Previous.ActiveN != 2 {
		t.Fatalf("a new build: own %+v basis %+v", own, b)
	}
}
