package load

import "testing"

const mib = 1 << 20

func host(busy, some, availGiB float64) Host {
	return Host{VCPUs: 8, WindowS: 1, Busy: busy, CPUSome: some, MemTotal: 31 * gib, MemAvailable: int64(availGiB * gib)}
}

func dev(name string, cores float64) UnitSample {
	return UnitSample{Unit: Unit{Device: name, Name: "u-" + name, Role: RoleDevice}, Cores: cores, AnonBytes: 500 * mib}
}

// The A/B's two sides of the knee, as the readout reads them: 12 active devices at PSI 74 and busy 0.94 are under it on 8 vCPUs;
// 16 at PSI 86 and busy 0.98 are over it on both live guards.
func TestTheABArmsSitEitherSideOfTheKnee(t *testing.T) {
	var twelve, sixteen []UnitSample
	for i := range 16 {
		d := dev(string(rune('a'+i)), 0.44)
		if i < 12 {
			twelve = append(twelve, d)
		}
		sixteen = append(sixteen, d)
	}
	under := Assess(&Sample{Host: host(0.935, 74, 19.2), Units: twelve})
	if !under.UnderKnee || under.ActiveN != 12 || under.KneeCores != 9.6 || under.DemandCores != 9.48 || under.MeasuredCores != 5.28 {
		t.Fatalf("12 active: %+v", under)
	}
	over := Assess(&Sample{Host: host(0.98, 86, 16), Units: sixteen})
	if over.UnderKnee {
		t.Fatalf("16 active read as under the knee: %+v", over.Guards)
	}
	for _, g := range over.Guards { // 16 x 0.79 = 12.64 cores asked of 9.6, though the units used only 7.04
		if !g.Over {
			t.Errorf("guard %s not over at 16 active: %+v", g.Name, g)
		}
	}
}

// A live guard is over at its knee value itself; the demand may reach its own.
func TestAGuardIsOverAtItsLimitTheDemandIsNot(t *testing.T) {
	at := Assess(&Sample{Host: host(KneeBusy, KneePSISome, 20)})
	if at.UnderKnee || !at.Guards[1].Over || !at.Guards[2].Over {
		t.Fatalf("at the live limits: %+v", at.Guards)
	}
	var full []UnitSample
	for i := range 12 { // 12 x 0.79 = 9.48 of 9.6: under; a 13th asks 10.27
		full = append(full, dev(string(rune('a'+i)), 0.3))
	}
	if edge := Assess(&Sample{Host: host(0.5, 10, 20), Units: full}); edge.Guards[0].Over || !edge.UnderKnee {
		t.Fatalf("12 active on 8 vCPUs: %+v", edge.Guards[0])
	}
	if past := Assess(&Sample{Host: host(0.5, 10, 20), Units: append(full, dev("m", 0.3))}); !past.Guards[0].Over {
		t.Fatalf("13 active on 8 vCPUs: %+v", past.Guards[0])
	}
}

// Idle is under ActiveCores, paused is whatever pause says, and neither adds demand; a paused device is never active.
func TestActivityByCoresAndPause(t *testing.T) {
	paused := dev("p", 0.9)
	paused.Paused = true
	r := Assess(&Sample{Host: host(0.2, 5, 25), Units: []UnitSample{dev("a", ActiveCores), dev("i", 0.02), paused}})
	if r.ActiveN != 1 || r.IdleN != 1 || r.PausedN != 1 || r.DemandCores != ActivePrior || r.MeasuredCores != ActiveCores {
		t.Fatalf("counts: %+v", r)
	}
	if r.Devices[2].Activity != Paused {
		t.Fatalf("a paused device read as %s", r.Devices[2].Activity)
	}
}

// Background work: no CPU against the knee whatever it uses (it runs at idle weight), its role's reserve kept beyond what its
// anon already holds, and the build marks the cache window. The headroom takes the reserve and the background's share.
func TestBackgroundCountsMemoryReserveNotCPU(t *testing.T) {
	build := UnitSample{Unit: Unit{Device: "bgcache", Name: "u-b", Role: RoleBuild}, Cores: 2.5, AnonBytes: 2 * gib, FileBytes: 7 * gib}
	pass := UnitSample{Unit: Unit{Device: "bgcache", Name: "u-p", Role: RolePass}, Cores: 1, AnonBytes: 2 * gib}
	r := Assess(&Sample{Host: host(0.4, 20, 28), Units: []UnitSample{build, pass}})
	if r.DemandCores != 0 || r.MeasuredCores != 0 || r.ActiveN != 0 || r.BackgroundN != 2 || !r.CacheBuilding {
		t.Fatalf("background read as demand: %+v", r)
	}
	if r.BgReserve != 3*gib { // the build holds 2 of its 5 GiB; the pass already holds more than its 1.6
		t.Fatalf("background reserve %d, want %d", r.BgReserve, int64(3*gib))
	}
	wantReserve := int64(6984) * mib // 0.22 of 31 GiB, to the MiB
	if r.MemReserve != wantReserve || r.MemHeadroom != 28*gib-wantReserve-3*gib {
		t.Fatalf("reserve %d headroom %d", r.MemReserve, r.MemHeadroom)
	}
}

// The window measured on the lab: MemAvailable 4.0 GiB of 31 is under the floor, so the headroom is negative.
func TestTheCacheWindowStallReadsUnderTheFloor(t *testing.T) {
	r := Assess(&Sample{Host: host(0.78, 50, 4.0)})
	if r.MemHeadroom >= 0 {
		t.Fatalf("headroom %d at 4 GiB free of 31", r.MemHeadroom)
	}
	if !r.ReadoutOnly {
		t.Fatal("PR 1's readout must say it decides nothing")
	}
}

// The tracker's last minute decides activity over the 1 s window (a looping device can sit idle for a second between its
// runs), and an active device's demand is its prediction.
func TestTheLastMinuteDecidesActivityAndThePredictionTheDemand(t *testing.T) {
	quiet := dev("q", 0.01)
	quiet.Minute = &Minute{Asked: 0.6, Used: 0.5, Active: true}
	quiet.Predicted = &Prediction{Source: FromApp, DemandCores: 0.5}
	busy := dev("b", 0.9)
	busy.Minute = &Minute{Asked: 0.03, Used: 0.03}
	r := Assess(&Sample{Host: host(0.3, 10, 20), Units: []UnitSample{quiet, busy}})
	if r.ActiveN != 1 || r.IdleN != 1 || r.Devices[0].Activity != Active || r.DemandCores != 0.5 || r.ModelledN != 1 {
		t.Fatalf("%+v", r)
	}
}
