package lifecycleverbs

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/load"
)

const admitBuild = "d055f0ad976117e6e12d02a8034c7f756b778bba85fc17eb1509fa0f949e1d1d"

// admitCall runs `_admit` over sessions, with sample answering the box and price the cost model (nil: the prior).
func admitCall(t *testing.T, sessions map[string]string, args string, sample func(context.Context, []load.Unit) (load.Sample, error),
	price func(context.Context, load.Key) load.Prediction,
) map[string]any {
	t.Helper()
	reads := psReads(t, sessions)
	reads.Load, reads.Price = sample, price
	var out statusOut
	if _, err := (&Admit{Reads: reads}).Handle(t.Context(), memberCall(t, "_admit", args, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	return jsonOut(t, &out)
}

func quietBox(units []load.Unit) load.Sample {
	s := load.Sample{Host: load.Host{VCPUs: 8, WindowS: 1, Busy: 0.3, CPUSome: 10, MemTotal: 31 << 30, MemAvailable: 24 << 30}}
	for _, u := range units {
		s.Units = append(s.Units, load.UnitSample{Unit: u, AnonBytes: 600 << 20})
	}
	return s
}

// DESIGN-density-6-admission PR 3: a quiet box admits, and the new device is priced from its app's figures under the key the
// caller names; the shared-cache build being live prices it uncached.
func TestAdmitPricesTheNewDeviceByItsAppAndCacheState(t *testing.T) {
	var priced load.Key
	obj := admitCall(t, loadSessions(), `{"bundle":"org.example.app","build":"`+admitBuild+`"}`,
		func(_ context.Context, units []load.Unit) (load.Sample, error) { return quietBox(units), nil },
		func(_ context.Context, k load.Key) load.Prediction {
			priced = k
			return load.Prediction{Source: load.FromApp, DemandCores: 0.7, AnonBytes: 1 << 30}
		})
	if obj["admit"] != true || obj["reason"] != nil {
		t.Fatalf("a quiet box: want admit, got %v", obj)
	}
	if priced.Bundle != "org.example.app" || priced.Build != admitBuild || !priced.Uncached {
		t.Fatalf("priced %+v: want the named app, uncached (the bgcache build is live)", priced)
	}
	if l, _ := obj["load"].(map[string]any); l["readout_only"] != false {
		t.Fatalf("an admission readout is not readout-only: %v", l)
	}
}

// An up in line knows its app and not yet its build: the core prices the app all the same.
func TestAdmitPricesAnAppWhoseBuildIsNotNamed(t *testing.T) {
	var priced load.Key
	admitCall(t, loadSessions(), `{"bundle":"org.example.app","hold":true}`,
		func(_ context.Context, units []load.Unit) (load.Sample, error) { return quietBox(units), nil },
		func(_ context.Context, k load.Key) load.Prediction {
			priced = k
			return load.Prediction{Source: load.FromApp, DemandCores: 0.7, AnonBytes: 1 << 30}
		})
	if priced.Bundle != "org.example.app" || priced.Build != "" {
		t.Fatalf("priced %+v: want the app with no build", priced)
	}
}

// An up --runtime device has no shared cache, so up asks with uncached and the core prices it so when no cache build
// is live; without the flag the same box prices it cached.
func TestAdmitPricesAnUncachedAskUncached(t *testing.T) {
	sessions := loadSessions()
	delete(sessions, "bgcache") // no cache build live: only the ask can make the device uncached
	for _, tc := range []struct {
		args string
		want bool
	}{{`{}`, false}, {`{"uncached":false}`, false}, {`{"uncached":true}`, true}} {
		var priced load.Key
		obj := admitCall(t, sessions, tc.args,
			func(_ context.Context, units []load.Unit) (load.Sample, error) { return quietBox(units), nil },
			func(_ context.Context, k load.Key) load.Prediction {
				priced = k
				return load.Prediction{Source: load.FromPrior, DemandCores: 0.7, AnonBytes: 1 << 30}
			})
		if obj["admit"] != true || priced.Uncached != tc.want {
			t.Fatalf("%s: priced uncached=%v (want %v), answer %v", tc.args, priced.Uncached, tc.want, obj)
		}
	}
}

// Priced by the core's own priors: with 2 GiB free over the reserve a cached device (1.5 GiB) starts and an uncached one
// (2.6 GiB) is refused for memory.
func TestAdmitRefusesAnUncachedAskTheBoxHasNoRoomFor(t *testing.T) {
	sessions := loadSessions()
	delete(sessions, "bgcache")
	tight := func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := quietBox(units)
		s.Host.MemAvailable = load.MemReserve(s.Host.MemTotal) + 2<<30
		return s, nil
	}
	if obj := admitCall(t, sessions, `{}`, tight, nil); obj["admit"] != true {
		t.Fatalf("a cached device fits in 2 GiB: %v", obj)
	}
	if obj := admitCall(t, sessions, `{"uncached":true}`, tight, nil); obj["admit"] != false || obj["reason"] != "memory" {
		t.Fatalf("an uncached device does not fit in 2 GiB: %v", obj)
	}
}

// The caller's own device is not counted against itself: its record may already exist while `up` asks.
func TestAdmitLeavesTheCallersOwnDeviceOut(t *testing.T) {
	var asked []load.Unit
	admitCall(t, loadSessions(), `{"for_device":"d1"}`, func(_ context.Context, units []load.Unit) (load.Sample, error) {
		asked = units
		return quietBox(units), nil
	}, nil)
	for _, u := range asked {
		if u.Device == "d1" {
			t.Fatalf("sampled the caller's own device: %+v", asked)
		}
	}
}

// A box over the knee answers wait with the reason and why; nothing is refused for good.
func TestAdmitAnswersWaitWithTheReason(t *testing.T) {
	obj := admitCall(t, loadSessions(), `{}`, func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := quietBox(units)
		s.Host.CPUSome, s.Host.Busy = 90, 0.95
		return s, nil
	}, nil)
	if obj["admit"] != false || obj["reason"] != string(load.ReasonPressure) || obj["why"] == nil {
		t.Fatalf("PSI 90, a quiet account: want wait for pressure, got %v", obj)
	}
}

// Devices still starting count: the pace, and the memory they will still take.
func TestAdmitCountsStartingDevices(t *testing.T) {
	sessions := loadSessions()
	starting := `"state":"launching","prefix":"/s/dn-bbbbbb/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5`
	sessions["d2"] = `{"id":"s-3","device":"d2","unit":"ios-linux-app-h85-I-20261214T072600Z-aaaaaa",` + starting + `}`
	sessions["d3"] = `{"id":"s-4","device":"d3","unit":"ios-linux-app-h85-I-20261214T072601Z-bbbbbb",` + starting + `}`
	obj := admitCall(t, sessions, `{}`, func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := quietBox(units)
		s.Host.VCPUs = 4
		return s, nil
	}, nil)
	if obj["admit"] != false || obj["reason"] != string(load.ReasonStarting) {
		t.Fatalf("2 starting on 4 vCPUs (pace %d): want starting, got %v", load.StartPace(4), obj)
	}
}

// A device that is starting takes what its own app takes, not what the asking one does: three starting devices of a heavy app hold
// 0.1 GiB each and want 2; with 3.5 GiB free over the reserve a light app does not start beside them. One whose record names no app
// counts as an unknown app.
func TestAdmitPricesAStartingDeviceAsItsOwnApp(t *testing.T) {
	box := func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := load.Sample{Host: load.Host{VCPUs: 32, WindowS: 1, Busy: 0.1, CPUSome: 1, MemTotal: 32 << 30, MemAvailable: load.MemReserve(32<<30) + 7<<29}}
		for _, u := range units {
			s.Units = append(s.Units, load.UnitSample{Unit: u, AnonBytes: 100 << 20})
		}
		return s, nil
	}
	price := func(_ context.Context, k load.Key) load.Prediction {
		p := load.Prediction{Source: load.FromApp, DemandCores: 0.3, AnonBytes: 500 << 20}
		switch {
		case k.Bundle == "org.example.heavy" && k.Build == admitBuild:
			p.AnonBytes = 2000 << 20
		case k.Bundle == "": // an app of which only the name is asked is the light one
			p = load.Predict(k, load.Figures{}, load.Basis{})
		}
		return p
	}
	for app, admits := range map[string]bool{
		`{"bundle_id":"org.example.heavy","receipt_sha256":"` + admitBuild + `"}`: false,
		`{"bundle_id":"org.example.light","receipt_sha256":"` + admitBuild + `"}`: true,
		`{}`: false,
	} {
		sessions := map[string]string{}
		for _, d := range []string{"h1", "h2", "h3"} {
			sessions[d] = `{"id":"s-` + d + `","device":"` + d + `","unit":"ios-linux-app-h85-I-20261214T07260` + d[1:] + `Z-aaaaa` + d[1:] + `","state":"launching",` +
				`"prefix":"/s/dn-bbbbbb/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app":` + app + `}`
		}
		obj := admitCall(t, sessions, `{"bundle":"org.example.light","hold":true}`, box, price)
		if obj["admit"] != admits || !admits && obj["reason"] != "memory" {
			t.Fatalf("three starting devices of %s: want admit %v, got %v", app, admits, obj)
		}
	}
}

// root 12-16: a first device that fits only without the runtime's own build is admitted, and the answer says what the up does
// to the build (MEASURED onboarding-3, .43, 2 vCPU / 7.7 GiB: this box refused it "the box is full").
func TestAdmitAnswersWhatAFirstUpDoesToTheBuild(t *testing.T) {
	obj := admitCall(t, loadSessions(), `{"for_device":"d1"}`, func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := load.Sample{Host: load.Host{VCPUs: 2, WindowS: 1, CPUSome: 10, MemTotal: 8290013184, MemAvailable: 5870809088}}
		for _, u := range units {
			s.Units = append(s.Units, load.UnitSample{Unit: u, AnonBytes: 1603792896})
		}
		return s, nil
	}, nil)
	if obj["admit"] != true || obj["preempt"] != load.PreemptStop || !strings.Contains(fmt.Sprint(obj["why"]), "build stops") {
		t.Fatalf("a first device beside the build on a small box: want admit that stops it, got %v", obj)
	}
}

// The administrator's FROSTLINE_MAX_DEVICES is a plain count.
func TestAdmitHoldsTheOperatorCount(t *testing.T) {
	t.Setenv("FROSTLINE_MAX_DEVICES", "1")
	obj := admitCall(t, loadSessions(), `{}`, func(_ context.Context, units []load.Unit) (load.Sample, error) { return quietBox(units), nil }, nil)
	if obj["admit"] != false || obj["reason"] != string(load.ReasonCount) || obj["max_devices"] != 1.0 {
		t.Fatalf("1 device up of a cap of 1: want devices, got %v", obj)
	}
}

// A host without a load reader admits, and says why.
func TestAdmitWithoutALoadReaderAdmits(t *testing.T) {
	obj := admitCall(t, loadSessions(), `{}`, nil, nil)
	if obj["admit"] != true || obj["note"] == nil {
		t.Fatalf("no reader: want admit with a note, got %v", obj)
	}
}

// burstBox is a quiet box of vcpus where every new device is predicted at cores and 1 GiB.
func burstBox(t *testing.T, h *Admit, docs map[string]string, vcpus int, cores float64, now *time.Time) {
	t.Helper()
	h.Reads = psReads(t, docs)
	h.Load = func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := quietBox(units)
		s.Host.VCPUs = vcpus
		return s, nil
	}
	h.Price = func(context.Context, load.Key) load.Prediction {
		return load.Prediction{Source: load.FromApp, DemandCores: cores, AnonBytes: 1 << 30}
	}
	h.Now = func() time.Time { return *now }
}

func ask(t *testing.T, h *Admit, args string) map[string]any {
	t.Helper()
	var out statusOut
	if _, err := h.Handle(t.Context(), memberCall(t, "_admit", args, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	return jsonOut(t, &out)
}

// Ups that ask together are paced one by one: an admitted up holds its place (--hold), so the next asks see it starting.
// Asks without --hold (doctor-like reads, a warm-pool check) hold nothing.
func TestHeldPlacesPaceABurstOfUps(t *testing.T) {
	now := time.Unix(1100, 0)
	h := &Admit{}
	burstBox(t, h, map[string]string{}, 8, 0.8, &now)
	for _, dev := range []string{"p1", "p2", "p3"} {
		if obj := ask(t, h, `{"for_device":"`+dev+`"}`); obj["admit"] != true {
			t.Fatalf("%s without --hold: %v", dev, obj)
		}
	}
	for i, dev := range []string{"b1", "b2", "b3", "b4", "b5"} {
		obj := ask(t, h, `{"for_device":"`+dev+`","hold":true}`)
		if want := i < 4; obj["admit"] != want || (!want && obj["reason"] != "starting") {
			t.Fatalf("%s (%d held before it): admit %v reason %v, want admit %v (pace 4 on 8 vCPUs)", dev, i, obj["admit"], obj["reason"], want)
		}
	}
	if obj := ask(t, h, `{"for_device":"b1","hold":true}`); obj["admit"] != true {
		t.Fatalf("an up asking again for itself is not held back by its own place: %v", obj)
	}
}

// A held place counts its predicted CPU: on 16 vCPUs (pace 4, knee 21.92) devices of 6 cores are admitted while 3 are held
// (18 asked) and the 4th waits for CPU.
func TestHeldPlacesCountTheirCPU(t *testing.T) {
	now := time.Unix(1100, 0)
	h := &Admit{}
	burstBox(t, h, map[string]string{}, 16, 6, &now)
	for i, dev := range []string{"c1", "c2", "c3", "c4"} {
		obj := ask(t, h, `{"for_device":"`+dev+`","hold":true}`)
		if want := i < 3; obj["admit"] != want || (!want && obj["reason"] != "cpu") {
			t.Fatalf("%s: admit %v reason %v, want admit %v", dev, obj["admit"], obj["reason"], want)
		}
	}
}

// A place ends when its session is written (it is a device the box counts now), or after grantHold when it never is.
func TestAHeldPlaceEndsAtItsSessionOrItsHold(t *testing.T) {
	now := time.Unix(1100, 0)
	h := &Admit{}
	burstBox(t, h, map[string]string{}, 4, 0.8, &now)
	ask(t, h, `{"for_device":"b1","hold":true}`)
	ask(t, h, `{"for_device":"b2","hold":true}`)
	ready := `"state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5`
	burstBox(t, h, map[string]string{"b1": `{"id":"s-1","device":"b1","unit":"` + loadUnitD1 + `",` + ready + `}`}, 4, 0.8, &now)
	if obj := ask(t, h, `{"for_device":"b3","hold":true}`); obj["admit"] != true {
		t.Fatalf("b1's session is written, so only b2 holds a place: %v", obj)
	}
	if obj := ask(t, h, `{"for_device":"b4","hold":true}`); obj["admit"] != false {
		t.Fatalf("b2 and b3 hold places: want a wait, got %v", obj)
	}
	now = now.Add(grantHold + time.Second)
	if obj := ask(t, h, `{"for_device":"b4","hold":true}`); obj["admit"] != true || len(h.granted) != 1 {
		t.Fatalf("after grantHold the unwritten places end: %v, held %v", obj, h.granted)
	}
}

// SEC-3049 F6: a held place ends when the up that asked for it does (canary-lite 12-14: eight ups a down ended mid-boot each
// held a place for grantHold, and every up after the second waited in line: down-during-boot 384 s, was 63 s). The up is
// known by its pid and pidfs inode, so another process given the same pid does not keep the place.
func TestAHeldPlaceEndsWithItsUp(t *testing.T) {
	now := time.Unix(1100, 0)
	running := map[int]uint64{101: 9101, 102: 9102}
	h := &Admit{
		Inode: func(pid int) (uint64, bool) { ino, ok := running[pid]; return ino, ok },
		Runs:  func(pid int, ino uint64) bool { return running[pid] == ino },
	}
	burstBox(t, h, map[string]string{}, 4, 0.8, &now)
	askAs := func(args string, pid int32) map[string]any {
		t.Helper()
		var out statusOut
		c := memberCall(t, "_admit", args, "alice", &out, wire.OutputJSON)
		c.Principal.PID = pid
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		return jsonOut(t, &out)
	}
	askAs(`{"for_device":"b1","hold":true}`, 101)
	askAs(`{"for_device":"b2","hold":true}`, 102)
	if obj := askAs(`{"for_device":"b3","hold":true}`, 103); obj["admit"] != false || obj["reason"] != "starting" {
		t.Fatalf("b1 and b2's ups run and hold places on a pace of 2: want a wait for starting, got %v", obj)
	}
	delete(running, 101) // b1's up was ended by a down before it wrote its session
	running[103] = 9103
	if obj := askAs(`{"for_device":"b3","hold":true}`, 103); obj["admit"] != true {
		t.Fatalf("b1's up has ended, so only b2 holds a place: want admit, got %v", obj)
	}
	running[102] = 9999 // b2's up ended and its pid went to another process
	if obj := askAs(`{"for_device":"b4","hold":true}`, 104); obj["admit"] != true {
		t.Fatalf("b2's pid now names another process, so only b3 holds a place: want admit, got %v", obj)
	}
	if _, held := h.granted["b2"]; held {
		t.Fatalf("b2's place outlived its up: %v", h.granted)
	}
}

// A device that is starting and does not read active yet still counts its predicted CPU (lab 5 12-14: a wave of cached
// starts each saw the box before the others' CPU showed, and 16 started on 8 vCPUs, 12.7 cores asked of a 10.96 knee).
func TestStartingDevicesCountTheirCPUBeforeTheyReadActive(t *testing.T) {
	now := time.Unix(1100, 0)
	booting := `"state":"booting","prefix":"/s/dn-aaaaaa/p","t_up":1099,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5`
	docs := map[string]string{}
	for i, unit := range []string{"ios-linux-app-h85-I-20261214T072541Z-a00001", "ios-linux-app-h85-I-20261214T072541Z-a00002", "ios-linux-app-h85-I-20261214T072541Z-a00003"} {
		dev := fmt.Sprintf("s%d", i+1)
		docs[dev] = `{"id":"s-` + dev + `","device":"` + dev + `","unit":"` + unit + `",` + booting + `}`
	}
	h := &Admit{}
	burstBox(t, h, docs, 16, 6, &now) // knee 21.92 cores; 3 starting x 6 + this 6 = 24; the units read idle (no minute, 0 cores)
	obj := ask(t, h, `{"for_device":"n1","hold":true}`)
	if obj["admit"] != false || obj["reason"] != "cpu" {
		t.Fatalf("3 starting devices of 6 cores each read idle: want a wait for cpu, got %v", obj)
	}
	burstBox(t, h, docs, 16, 1, &now) // 3 + 1 cores: room
	if obj := ask(t, h, `{"for_device":"n1","hold":true}`); obj["admit"] != true {
		t.Fatalf("3 starting devices of 1 core each: want admit, got %v", obj)
	}
	// SEC-3049 E2: a starting unit that already reads active is the readout's, never counted twice: 3 x 5 cores read
	// active + 5 = 20 of 21.92 admits; counted twice it would be 35.
	h.Load = func(_ context.Context, units []load.Unit) (load.Sample, error) {
		s := quietBox(units)
		s.Host.VCPUs = 16
		for i := range s.Units {
			s.Units[i].Minute = &load.Minute{Active: true}
			s.Units[i].Predicted = &load.Prediction{Source: load.FromApp, DemandCores: 5}
		}
		return s, nil
	}
	h.Price = func(context.Context, load.Key) load.Prediction {
		return load.Prediction{Source: load.FromApp, DemandCores: 5, AnonBytes: 1 << 30}
	}
	if obj := ask(t, h, `{"for_device":"n1"}`); obj["admit"] != true { // n1's own held place is not a fourth start
		t.Fatalf("3 starting devices reading active at 5 cores each + 5: want admit (no double count), got %v", obj)
	}
}

// SEC-3049 E1: a device starting for longer than startingHold (a hung launch) no longer holds its account's start slots
// or cores, and a wait names it with the command that ends it; one starting for 3 min still counts.
func TestAStuckStartNoLongerHoldsTheLine(t *testing.T) {
	now := time.Unix(10_000, 0)
	doc := func(dev, unit string, ago time.Duration) string {
		return `{"id":"s-` + dev + `","device":"` + dev + `","unit":"` + unit + `","state":"launch-pending","prefix":"/s/dn-aaaaaa/p","t_up":` +
			fmt.Sprint(now.Add(-ago).Unix()) + `,"bound_end":20000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	const u1, u2, u3 = "ios-linux-app-h85-I-20261214T072541Z-b00001", "ios-linux-app-h85-I-20261214T072541Z-b00002", "ios-linux-app-h85-I-20261214T072541Z-b00003"
	h := &Admit{}
	burstBox(t, h, map[string]string{"hung1": doc("hung1", u1, 11*time.Minute), "hung2": doc("hung2", u2, 40*time.Minute)}, 4, 0.8, &now)
	if obj := ask(t, h, `{"for_device":"n1"}`); obj["admit"] != true {
		t.Fatalf("2 launches stuck past %v on a pace of 2: want admit, got %v", startingHold, obj)
	}
	burstBox(t, h, map[string]string{"s1": doc("s1", u1, 3*time.Minute), "s2": doc("s2", u2, 3*time.Minute), "hung": doc("hung", u3, 11*time.Minute)}, 4, 0.8, &now)
	obj := ask(t, h, `{"for_device":"n1"}`)
	why, _ := obj["why"].(string)
	if obj["admit"] != false || obj["reason"] != "starting" || !strings.Contains(why, "frostline down hung") {
		t.Fatalf("2 starting for 3 min on a pace of 2, 1 stuck: want a wait for starting naming the stuck one, got %v", obj)
	}
	// SEC-3049 G1: a relaunch and a warm claim keep their old t_up; their start is the relaunch_t0 or claimed_at, so they
	// count, and neither is ever named as stuck.
	old := fmt.Sprint(now.Add(-2 * time.Hour).Unix())
	rec := func(dev, unit, state, extra string) string {
		return `{"id":"s-` + dev + `","device":"` + dev + `","unit":"` + unit + `","state":"` + state + `","prefix":"/s/dn-aaaaaa/p","t_up":` + old +
			extra + `,"bound_end":20000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	burstBox(t, h, map[string]string{
		"relaunched": rec("relaunched", u1, "relaunching", `,"relaunch_t0":`+fmt.Sprint(now.Add(-5*time.Second).Unix())),
		"claimed":    rec("claimed", u2, "launching", `,"standby":{"claimed_at":`+fmt.Sprint(now.Add(-3*time.Second).Unix())+`,"claim_bundle_id":"com.example.a"}`),
	}, 4, 0.8, &now)
	obj = ask(t, h, `{"for_device":"n1"}`)
	why, _ = obj["why"].(string)
	if obj["admit"] != false || obj["reason"] != "starting" || obj["stuck"] != nil || strings.Contains(why, "frostline down") {
		t.Fatalf("a relaunch 5 s ago and a claim 3 s ago, both with a 2 h old t_up, on a pace of 2: want a wait for starting that names no one, got %v", obj)
	}
	// A start past the hold in any state but launch-pending is not counted, and not named either: its next step is not `down`.
	burstBox(t, h, map[string]string{"r1": rec("r1", u1, "relaunching", `,"relaunch_t0":`+old), "r2": rec("r2", u2, "booting", "")}, 4, 0.8, &now)
	if obj := ask(t, h, `{"for_device":"n1"}`); obj["admit"] != true || obj["stuck"] != nil {
		t.Fatalf("a relaunch and a boot both 2 h old: want admit naming no one, got %v", obj)
	}
}
