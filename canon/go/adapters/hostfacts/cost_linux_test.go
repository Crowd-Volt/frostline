package hostfacts

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/domain/load"
)

type memBook struct{ rows map[load.Key]load.Figures }

func (b *memBook) AppCosts(_ context.Context, bundle string) ([]load.KeptCost, error) {
	var out []load.KeptCost
	for k, f := range b.rows {
		if k.Bundle == bundle {
			out = append(out, load.KeptCost{Key: k, Figures: f})
		}
	}
	return out, nil
}

func (b *memBook) SaveAppCost(_ context.Context, k load.Key, f load.Figures) error {
	b.rows[k] = f
	return nil
}

const unitC = "ios-linux-app-h85-I-20261214T072600Z-c0ffee"

// buildA is a well formed receipt digest.
func buildA() string { return strings.Repeat("a", 64) }

func session(device, id, unit, bundle string) json.RawMessage {
	return json.RawMessage(`{"device":"` + device + `","id":"` + id + `","unit":"` + unit + `","state":"ready",` +
		`"app":{"bundle_id":"` + bundle + `","receipt_sha256":"` + buildA() + `"}}`)
}

func (b *loadBox) pressure(unit string, totalUsec int64) {
	b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+unit+".service/cpu.pressure",
		"some avg10=1.00 avg60=1.00 avg300=1.00 total="+i64s(totalUsec)+"\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
}

func tracker(b *loadBox, book *memBook, docs map[string]json.RawMessage, clock *time.Time) *CostTracker {
	return &CostTracker{Book: book, Roots: b.roots, UID: b.uid, Now: func() time.Time { return *clock },
		Sessions: func(context.Context) (map[string]json.RawMessage, error) { return docs, nil }}
}

// The first tick only marks a unit; the next, a minute later, learns the minute: cores asked = used + waited over the gap,
// active by use, anon (shmem included). A device that started while the shared-cache build ran is keyed uncached for its
// unit's life; the build itself is never learnt.
func TestTheTrackerLearnsAMinuteAskedNotJustUsed(t *testing.T) {
	b := newLoadBox(t)
	b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+unitC+".service/memory.stat", "anon 100\nshmem 0\nfile 5\n")
	b.usage(unitC, 0)
	b.pressure(unitA, 0)
	b.pressure(unitC, 0)
	book := &memBook{rows: map[load.Key]load.Figures{}}
	clock := time.Date(2026, 12, 14, 9, 0, 0, 0, time.UTC)
	docs := map[string]json.RawMessage{
		"d1":      session("d1", "s-1", unitA, "xyz.blueskyweb.app"),
		"bgcache": session("bgcache", "bgcache-20261214T090000", unitB, ""),
	}
	tr := tracker(b, book, docs, &clock)
	tr.Tick(t.Context())
	if len(book.rows) != 0 {
		t.Fatalf("a first sight learnt %+v", book.rows)
	}
	docs["d2"] = session("d2", "s-2", unitC, "dev.frostline.parity.lab") // starts after the build is gone: cached
	delete(docs, "bgcache")
	clock = clock.Add(time.Minute)
	b.usage(unitA, 1_000_000+26_400_000) // 0.44 core used over the minute
	b.pressure(unitA, 9_000_000)         // and 0.15 core waited
	tr.Tick(t.Context())
	key := load.Key{Bundle: "xyz.blueskyweb.app", Build: buildA(), Uncached: true}
	f, ok := book.rows[key]
	if !ok || len(book.rows) != 1 || f.ActiveN != 1 || !near(f.ActiveCores, 0.59) || f.AnonBytes != 2029060096+209715200 {
		t.Fatalf("learnt %+v", book.rows)
	}
	clock = clock.Add(time.Minute)
	b.usage(unitC, 600_000) // 0.01 core: an idle minute
	tr.Tick(t.Context())
	cached := load.Key{Bundle: "dev.frostline.parity.lab", Build: buildA()}
	if g := book.rows[cached]; g.IdleN != 1 || g.ActiveN != 0 || g.AnonBytes != 100 {
		t.Fatalf("the cached device's idle minute: %+v (rows %+v)", g, book.rows)
	}
}

// A tick that comes less than 30 s after the last learns nothing; a unit that is gone is forgotten; a record with no well
// formed app is sampled for the readout but never learnt.
func TestTheTrackerSkipsEarlyTicksAndUnknownApps(t *testing.T) {
	b := newLoadBox(t)
	book := &memBook{rows: map[load.Key]load.Figures{}}
	clock := time.Date(2026, 12, 14, 9, 0, 0, 0, time.UTC)
	docs := map[string]json.RawMessage{"d1": session("d1", "s-1", unitA, "../etc")}
	tr := tracker(b, book, docs, &clock)
	tr.Tick(t.Context())
	clock = clock.Add(10 * time.Second)
	b.usage(unitA, 9_000_000)
	tr.Tick(t.Context())
	clock = clock.Add(time.Minute)
	b.usage(unitA, 69_000_000)
	tr.Tick(t.Context())
	if len(book.rows) != 0 {
		t.Fatalf("an app with no valid bundle id was learnt: %+v", book.rows)
	}
	s := load.Sample{Units: []load.UnitSample{{Unit: load.Unit{Device: "d1", Name: unitA, Role: load.RoleDevice}}}}
	tr.Annotate(t.Context(), &s)
	if m := s.Units[0].Minute; m == nil || !m.Active || s.Units[0].Key != nil {
		t.Fatalf("readout of the unkeyed device: %+v", s.Units[0])
	}
	delete(docs, "d1")
	tr.Tick(t.Context())
	if len(tr.marks) != 0 {
		t.Fatalf("a gone unit is still marked: %+v", tr.marks)
	}
}

// Annotate gives a device unit its key, the prediction for one active device of it and its last minute; the readout's
// demand then sums predictions, not the flat prior.
func TestAnnotatedDevicesDriveTheDemand(t *testing.T) {
	b := newLoadBox(t)
	key := load.Key{Bundle: "dev.frostline.parity.lab", Build: buildA()}
	book := &memBook{rows: map[load.Key]load.Figures{key: {ActiveCores: 0.30, ActiveN: 100, AnonBytes: 400 << 20, AnonN: 100}}}
	clock := time.Date(2026, 12, 14, 9, 0, 0, 0, time.UTC)
	tr := tracker(b, book, map[string]json.RawMessage{"d1": session("d1", "s-1", unitA, key.Bundle)}, &clock)
	b.pressure(unitA, 0)
	tr.Tick(t.Context())
	clock = clock.Add(time.Minute)
	b.usage(unitA, 1_000_000+18_000_000)
	tr.Tick(t.Context())
	s := load.Sample{Host: load.Host{VCPUs: 8, MemTotal: 31 << 30, MemAvailable: 20 << 30},
		Units: []load.UnitSample{{Unit: load.Unit{Device: "d1", Name: unitA, Role: load.RoleDevice}}}}
	tr.Annotate(t.Context(), &s)
	u := s.Units[0]
	if u.Key == nil || *u.Key != key || u.Predicted == nil || u.Predicted.Source != load.FromApp || u.Minute == nil || !u.Minute.Active {
		t.Fatalf("%+v", u)
	}
	r := load.Assess(&s)
	if r.ActiveN != 1 || r.DemandCores != u.Predicted.DemandCores || r.DemandCores >= load.ActivePrior {
		t.Fatalf("demand %v from prediction %+v", r.DemandCores, u.Predicted)
	}
}

// A start that waits in line asks every 2 s. A device whose last minute was busy and that has done nothing since counts as idle once it was
// quiet for quietFor, not when that minute is over: after twenty phones had tapped and stopped, the next start waited 52 s on an idle box
// (MEASURED 2027-01-02, 8 CPUs). One that an agent still works with counts as before, and so does one that begins again.
func TestADeviceThatWentQuietCountsAsIdleBeforeItsMinuteIsOver(t *testing.T) {
	b := newLoadBox(t)
	clock := time.Date(2026, 12, 14, 9, 0, 0, 0, time.UTC)
	tr := tracker(b, &memBook{rows: map[load.Key]load.Figures{}}, map[string]json.RawMessage{"d1": session("d1", "s-1", unitA, "dev.frostline.parity.lab")}, &clock)
	used := int64(1_000_000)
	// after is the answer to an ask that comes d later, the device having used cores for that long
	after := func(d time.Duration, cores float64) bool {
		clock, used = clock.Add(d), used+int64(cores*float64(d.Microseconds()))
		b.usage(unitA, used)
		s := load.Sample{Units: []load.UnitSample{{Unit: load.Unit{Device: "d1", Name: unitA, Role: load.RoleDevice}}}}
		tr.Annotate(t.Context(), &s)
		if m, kept := s.Units[0].Minute, tr.marks[unitA].minute; m == nil || !kept.Active || m.Used != kept.Used || m.Asked != kept.Asked {
			t.Fatalf("the minute itself changed: %+v", m)
		}
		return s.Units[0].Minute.Active
	}
	busyMinute := func() {
		clock, used = clock.Add(time.Minute), used+30_000_000
		b.usage(unitA, used)
		tr.Tick(t.Context())
	}
	b.usage(unitA, used)
	tr.Tick(t.Context())

	busyMinute()
	for i := range 4 {
		if !after(2*time.Second, 0.02) {
			t.Fatalf("idle after %d s of quiet", 2*(i+1))
		}
	}
	if after(2*time.Second, 0.02) {
		t.Fatal("still active after 10 s of quiet")
	}
	if !after(2*time.Second, 0.5) || !after(8*time.Second, 0.02) || after(2*time.Second, 0.02) {
		t.Fatal("a device that began again is not watched anew")
	}

	busyMinute() // an agent that taps every 8 s: 0.45 CPU seconds each time
	for range 5 {
		if !after(6*time.Second, 0.02) || !after(2*time.Second, 0.225) {
			t.Fatal("a device that is worked with counts as idle between two taps")
		}
	}

	busyMinute() // nobody asked until now: the time since the minute's end is one look
	if after(20*time.Second, 0.02) {
		t.Fatal("20 s of quiet since the minute's end count as active at the first ask")
	}
}

func near(a, b float64) bool { return a-b < 0.005 && b-a < 0.005 }

// A device that sleeps between its calls teaches its app's memory and no CPU, active minute or idle: the app would look cheap for the
// devices that never sleep. Its own minute is kept for admission.
func TestASleepersMinuteTeachesNoCPU(t *testing.T) {
	b := newLoadBox(t)
	key := load.Key{Bundle: "dev.frostline.parity.lab", Build: buildA()}
	book := &memBook{rows: map[load.Key]load.Figures{}}
	clock := time.Date(2026, 12, 14, 9, 0, 0, 0, time.UTC)
	doc := json.RawMessage(strings.Replace(string(session("d1", "s-1", unitA, key.Bundle)), `{`, `{"sleep_idle_s":3,`, 1))
	tr := tracker(b, book, map[string]json.RawMessage{"d1": doc}, &clock)
	b.pressure(unitA, 0)
	tr.Tick(t.Context())
	for _, used := range []int64{1_000_000 + 7_200_000, 1_000_000 + 7_260_000} { // 0.12 core over the first minute, 0.001 over the next
		clock = clock.Add(time.Minute)
		b.usage(unitA, used)
		tr.Tick(t.Context())
	}
	if f := book.rows[key]; f.ActiveN != 0 || f.IdleN != 0 || f.AnonN != 2 {
		t.Fatalf("learnt %+v", f)
	}
	mark := tr.marks[unitA]
	if mark == nil || mark.minute == nil || mark.minute.Active || mark.minute.Used != 0 {
		t.Fatalf("its last minute: %+v", mark)
	}
}
